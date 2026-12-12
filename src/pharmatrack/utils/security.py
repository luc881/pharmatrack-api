from fastapi import Depends, HTTPException, Request
from starlette import status
from ..models.users.orm import User
from ..models.roles.orm import Role
from ..models.stock_movements.orm import actor
from typing import Annotated
from sqlalchemy.orm import Session, selectinload
from ..db.session import get_db, db_dependency
from passlib.context import CryptContext
from fastapi.security import (
    HTTPBearer,
    HTTPAuthorizationCredentials,
    OAuth2PasswordRequestForm,
    OAuth2PasswordBearer,
)
from datetime import timedelta, datetime, timezone
import jwt
from jwt import InvalidTokenError as JWTError
import hashlib
import secrets
from pharmatrack.config import settings

bcrypt_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token")
oauth2_dependency = Annotated[str, Depends(oauth2_scheme)]
auth_dependency = Annotated[OAuth2PasswordRequestForm, Depends()]

# =========================================================
# 🔹 Constantes
# =========================================================
REFRESH_TOKEN_EXPIRE_DAYS = 7
# Caracteres del hash del refresh que van en el JWT (sid)
SID_LEN = 16


# =========================================================
# 🔹 Autenticación
# =========================================================
_DUMMY_HASH = bcrypt_context.hash("no-es-una-contraseña")


def authenticate_user(db, email: str, password: str):
    user_model = (
        db.query(User)
        .options(selectinload(User.role).selectinload(Role.permissions))
        .filter(User.email == email, User.deleted_at.is_(None))
        .first()
    )
    if not user_model:
        # Igual se paga un bcrypt: si no, responder más rápido delataba qué
        # correos son de alguien del personal
        bcrypt_context.verify(password, _DUMMY_HASH)
        return False
    if not bcrypt_context.verify(password, user_model.password):
        return False
    return user_model


# =========================================================
# 🔹 Access Token (JWT)
# =========================================================
def create_jwt_token(
    username: str,
    user_id: int,
    role: str,
    expires_delta: timedelta,
    permissions: list[str] | None = None,
    session_hash: str | None = None,
):
    encode = {
        "sub": username,
        "id": user_id,
        "role": role,
        "permissions": permissions or [],
    }
    if session_hash:
        # Ata el token a la sesión (el refresh guardado): al cerrar sesión o
        # cambiar la contraseña deja de servir ya, no hasta que caduque
        encode["sid"] = session_hash[:SID_LEN]
    expires = datetime.now(timezone.utc) + expires_delta
    encode.update({"exp": expires})
    return jwt.encode(encode, settings.secret_key, algorithm=settings.algorithm)


async def decode_jwt_token(token: oauth2_dependency, request: Request):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication",
        headers={"WWW-Authenticate": "Bearer"}
    )
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
        # Un token de cliente de la tienda NO sirve para el dashboard: su "id"
        # es de la tabla customers y podría chocar con el id de un usuario real.
        if payload.get("scope") == CUSTOMER_SCOPE:
            raise credentials_exception
        username: str = payload.get("sub")
        user_id: int = payload.get("id")
        user_role: str = payload.get("role")
        if username is None or user_id is None:
            raise credentials_exception
        # Quién y desde dónde, para el historial de stock (stock_movements)
        actor.set((user_id, f"{request.method} {request.url.path}"[:120]))
        return {"username": username, "id": user_id, "user_role": user_role, "sid": payload.get("sid")}
    except JWTError:
        raise credentials_exception


user_dependency = Annotated[dict, Depends(decode_jwt_token)]


# =========================================================
# 🔹 Clientes de la tienda (sitio público)
# =========================================================
# Token aparte del staff: mismo secreto, pero marcado con scope y rechazado
# explícitamente por decode_jwt_token. Un cliente nunca toca el dashboard.
CUSTOMER_SCOPE = "customer"
CUSTOMER_TOKEN_EXPIRE_DAYS = 30

customer_scheme = HTTPBearer(auto_error=False)


def create_customer_token(customer_id: int, email: str) -> str:
    encode = {
        "sub": email,
        "id": customer_id,
        "scope": CUSTOMER_SCOPE,
        "exp": datetime.now(timezone.utc) + timedelta(days=CUSTOMER_TOKEN_EXPIRE_DAYS),
    }
    return jwt.encode(encode, settings.secret_key, algorithm=settings.algorithm)


# Una cuenta eliminada conserva la fila (sus pedidos la referencian) con este
# dominio en el correo; su token, si quedó vivo, ya no entra a nada
DELETED_EMAIL_DOMAIN = "@eliminada.invalid"


def decode_customer_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(customer_scheme)],
    db: db_dependency,
):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise credentials_exception
    try:
        payload = jwt.decode(credentials.credentials, settings.secret_key,
                             algorithms=[settings.algorithm])
    except JWTError:
        raise credentials_exception
    # Al revés que arriba: aquí solo entran tokens de cliente, nunca de staff
    if payload.get("scope") != CUSTOMER_SCOPE or payload.get("id") is None:
        raise credentials_exception
    from ..models.customers.orm import Customer
    customer = db.get(Customer, payload["id"])
    if customer is None or customer.email.endswith(DELETED_EMAIL_DOMAIN):
        raise credentials_exception
    return {"id": payload["id"], "email": payload.get("sub")}


customer_dependency = Annotated[dict, Depends(decode_customer_token)]


# =========================================================
# 🔹 Refresh Token
# =========================================================
def hash_token(token: str) -> str:
    """En la BD solo va el sha256 de los tokens opacos (refresh y reset de
    contraseña): si se filtra la base, no sirven para entrar. Son aleatorios
    de 512 bits, así que no hace falta sal ni un hash lento."""
    return hashlib.sha256(token.encode()).hexdigest()


def create_refresh_token() -> str:
    """
    Genera un token aleatorio seguro para usar como refresh token.
    No es JWT — es un string opaco guardado en la BD.
    """
    return secrets.token_urlsafe(64)


def save_refresh_token(db: Session, user_id: int, refresh_token: str) -> None:
    """Guarda el refresh token y su fecha de expiración en el usuario."""
    user = db.query(User).filter(User.id == user_id).first()
    if user:
        user.remember_token = hash_token(refresh_token)
        user.refresh_token_expires_at = datetime.now(timezone.utc) + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
        db.commit()


def validate_refresh_token(db: Session, refresh_token: str) -> User:
    """
    Busca el usuario que tiene ese refresh token.
    Lanza 401 si no existe, ya fue invalidado, o expiró.
    """
    user = (
        db.query(User)
        .options(selectinload(User.role).selectinload(Role.permissions))
        .filter(User.remember_token == hash_token(refresh_token), User.deleted_at.is_(None))
        .first()
    )
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token"
        )
    if user.refresh_token_expires_at and user.refresh_token_expires_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        user.remember_token = None
        user.refresh_token_expires_at = None
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token"
        )
    return user


def revoke_refresh_token(db: Session, user_id: int) -> None:
    """Invalida el refresh token del usuario (logout)."""
    user = db.query(User).filter(User.id == user_id).first()
    if user:
        user.remember_token = None
        db.commit()


# =========================================================
# 🔹 Permisos
# =========================================================
def require_permission(permission: str):
    def checker(
        token_data: user_dependency,
        db: db_dependency
    ):
        user = db.query(User).filter(User.id == token_data["id"], User.deleted_at.is_(None)).first()
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid authentication credentials"
            )

        # ponytail: los tokens sin sid (de antes de este cambio) siguen hasta
        # caducar (30 min); desde aquí todos los emite el login/refresh con sid
        sid = token_data.get("sid")
        if sid and (user.remember_token or "")[:SID_LEN] != sid:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session ended"
            )

        if not user.role or user.role.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Role not assigned"
            )

        user_permissions = {perm.name for perm in user.role.permissions}

        if permission not in user_permissions:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not enough permissions"
            )

        return token_data
    return checker