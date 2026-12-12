from fastapi import BackgroundTasks, Depends, HTTPException, APIRouter, Request
from typing import Annotated
from sqlalchemy.orm import Session
from pydantic import BaseModel, EmailStr, Field, field_validator
from ...db.session import get_db, db_dependency
from fastapi.security import OAuth2PasswordRequestForm
from datetime import timedelta, datetime, timezone
from starlette import status
import secrets
import time
from ...utils.security import (
    authenticate_user,
    create_jwt_token,
    create_refresh_token,
    hash_token,
    save_refresh_token,
    validate_refresh_token,
    revoke_refresh_token,
    user_dependency,
    REFRESH_TOKEN_EXPIRE_DAYS,
    bcrypt_context,
)
from ...utils.rate_limit import limiter, LIMIT_AUTH, LIMIT_WRITE
from ...utils.logger import get_logger
from ...models.users.orm import User
from ...models.password_reset_tokens.orm import PasswordResetToken

logger = get_logger(__name__)

auth_dependency = Annotated[OAuth2PasswordRequestForm, Depends()]

PASSWORD_RESET_EXPIRE_MINUTES = 15
# Más de 3 links vivos a la vez para una cuenta = alguien insistiendo
MAX_ACTIVE_RESET_TOKENS = 3


class RefreshTokenRequest(BaseModel):
    refresh_token: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str = Field(..., max_length=200)
    new_password: str = Field(..., max_length=255)

    # Misma regla que al crear o cambiar la contraseña
    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("La contraseña debe tener al menos 8 caracteres.")
        if not any(c.isupper() for c in v):
            raise ValueError("Debe contener al menos una mayúscula.")
        if not any(c.isdigit() for c in v):
            raise ValueError("Debe contener al menos un número.")
        return v


router = APIRouter(
    prefix="/auth",
    tags=["Auth"]
)


# Freno por cuenta además del de IP: desde muchas IPs se podía probar sin
# límite contra un mismo correo.
# ponytail: memoria por proceso (con --workers 2 rinde el doble), igual que el
# limiter; Redis o una tabla si hiciera falta exacto.
MAX_FAILED_LOGINS = 10
FAILED_LOGIN_WINDOW = 15 * 60
_failed_logins: dict[str, list[float]] = {}


def _recent_failures(email: str) -> list[float]:
    now = time.monotonic()
    recent = [t for t in _failed_logins.get(email, []) if now - t < FAILED_LOGIN_WINDOW]
    _failed_logins[email] = recent
    return recent


def _record_failed_login(email: str) -> None:
    if len(_failed_logins) > 10_000:  # tope de memoria ante correos inventados
        _failed_logins.clear()
    _failed_logins.setdefault(email, []).append(time.monotonic())


# =========================================================
# POST /token
# =========================================================
@router.post("/token")
@limiter.limit(LIMIT_AUTH)
def login_user(request: Request, form_data: auth_dependency, db: db_dependency):
    email = form_data.username.strip().lower()
    if len(_recent_failures(email)) >= MAX_FAILED_LOGINS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos fallidos con esta cuenta. Espera 15 minutos.",
        )
    user = authenticate_user(db, form_data.username, form_data.password)
    if not user:
        _record_failed_login(email)
        logger.warning("Failed login attempt for email=%s", form_data.username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"}
        )

    permissions = [p.name for p in user.role.permissions] if user.role else []
    refresh_token = create_refresh_token()
    save_refresh_token(db, user.id, refresh_token)
    access_token = create_jwt_token(
        username=user.email,
        user_id=user.id,
        role=user.role.name if user.role else None,
        permissions=permissions,
        expires_delta=timedelta(minutes=30),
        session_hash=hash_token(refresh_token),
    )

    logger.info("User logged in id=%s email=%s", user.id, user.email)

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "expires_in": 30 * 60,
        "message": "Successful login"
    }


# =========================================================
# POST /refresh
# =========================================================
@router.post("/refresh")
@limiter.limit(LIMIT_WRITE)
def refresh_access_token(request: Request, payload: RefreshTokenRequest, db: db_dependency):
    user = validate_refresh_token(db, payload.refresh_token)

    permissions = [p.name for p in user.role.permissions] if user.role else []
    new_access_token = create_jwt_token(
        username=user.email,
        user_id=user.id,
        role=user.role.name if user.role else None,
        permissions=permissions,
        expires_delta=timedelta(minutes=30),
        session_hash=user.remember_token,
    )

    logger.info("Token refreshed for user id=%s", user.id)

    return {
        "access_token": new_access_token,
        "token_type": "bearer",
        "expires_in": 30 * 60,
    }


# =========================================================
# POST /logout
# =========================================================
@router.post("/logout")
@limiter.limit(LIMIT_WRITE)
def logout(request: Request, token_data: user_dependency, db: db_dependency):
    revoke_refresh_token(db, token_data["id"])
    logger.info("User logged out id=%s", token_data["id"])
    return {"message": "Successfully logged out"}


# =========================================================
# POST /forgot-password
# =========================================================
_FORGOT_RESPONSE = {"message": "Si el correo existe recibirás un link para restablecer tu contraseña"}

@router.post(
    "/forgot-password",
    status_code=status.HTTP_200_OK,
    summary="Solicitar reset de contraseña",
)
@limiter.limit(LIMIT_AUTH)
def forgot_password(request: Request, payload: ForgotPasswordRequest, db: db_dependency,
                    background: BackgroundTasks):

    user = db.query(User).filter(
        User.email == payload.email,
        User.deleted_at.is_(None),
    ).first()

    # Siempre devolver la misma respuesta — no revelar si el email existe
    if not user:
        return _FORGOT_RESPONSE

    # Tope por cuenta: desde muchas IPs se le podían mandar correos sin fin
    active = db.query(PasswordResetToken).filter(
        PasswordResetToken.user_id == user.id,
        PasswordResetToken.used.is_(False),
        PasswordResetToken.expires_at > datetime.now(timezone.utc),
    ).count()
    if active >= MAX_ACTIVE_RESET_TOKENS:
        logger.warning("Password reset throttled for user id=%s", user.id)
        return _FORGOT_RESPONSE

    token = secrets.token_urlsafe(64)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=PASSWORD_RESET_EXPIRE_MINUTES)

    reset_token = PasswordResetToken(
        token=hash_token(token),  # el correo lleva el token; la BD, su hash
        user_id=user.id,
        expires_at=expires_at,
        used=False,
    )
    db.add(reset_token)
    db.commit()

    # Después de responder: enviar tarda, y esa diferencia delataba qué
    # correos tienen cuenta
    background.add_task(_send_reset_email, user.id, user.email, token)

    logger.info("Password reset requested for user id=%s", user.id)
    return _FORGOT_RESPONSE


def _send_reset_email(user_id: int, email: str, token: str) -> None:
    from ...utils.email import send_password_reset_email
    try:
        send_password_reset_email(to_email=email, token=token)
    except Exception as e:
        logger.error("Password reset email FAILED for user id=%s error=%s", user_id, e, exc_info=True)


# =========================================================
# POST /reset-password
# =========================================================
@router.post(
    "/reset-password",
    status_code=status.HTTP_200_OK,
    summary="Restablecer contraseña con token",
)
@limiter.limit(LIMIT_AUTH)
def reset_password(request: Request, payload: ResetPasswordRequest, db: db_dependency):
    reset_token = db.query(PasswordResetToken).filter(
        PasswordResetToken.token == hash_token(payload.token),
    ).first()

    if not reset_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Token inválido o expirado",
        )

    if reset_token.used:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Este token ya fue utilizado",
        )

    if reset_token.expires_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Token inválido o expirado",
        )

    user = db.query(User).filter(User.id == reset_token.user_id).first()
    if not user or user.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Token inválido o expirado",
        )

    user.password = bcrypt_context.hash(payload.new_password)
    # Este y cualquier otro link pendiente de la cuenta quedan usados
    db.query(PasswordResetToken).filter(
        PasswordResetToken.user_id == user.id, PasswordResetToken.used.is_(False),
    ).update({"used": True}, synchronize_session=False)
    reset_token.used = True
    # Si alguien más tenía la sesión abierta, la pierde con la contraseña vieja
    user.remember_token = None
    user.refresh_token_expires_at = None
    db.commit()

    logger.info("Password reset completed for user id=%s", user.id)
    return {"message": "Contraseña actualizada correctamente"}