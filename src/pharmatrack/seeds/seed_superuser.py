from sqlalchemy.orm import Session
from pharmatrack.models.users.orm import User
from pharmatrack.models.roles.orm import Role
from pharmatrack.db.session import SessionLocal
from passlib.context import CryptContext
import secrets

from pharmatrack.config import settings

# Configuración para hashear contraseñas
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def seed_superuser(db: Session):
    """
    Crea un usuario administrador principal (superuser) si no existe.
    """

    SUPERUSER_EMAIL = settings.superuser_email
    SUPERUSER_NAME = "Adm"
    SUPERUSER_SURNAME = "Principal"

    # Buscar rol admin
    admin_role = db.query(Role).filter_by(name="admin").first()
    if not admin_role:
        raise ValueError("❌ No se encontró el rol 'admin'. Ejecuta primero seed_roles.py")

    # Solo en una BD sin admin. Buscar por correo no basta: si el admin le
    # cambiaba el correo a esta cuenta, cada arranque creaba otra con la
    # contraseña inicial.
    existing_admin = db.query(User).filter(
        User.role_id == admin_role.id, User.deleted_at.is_(None)
    ).first()
    if existing_admin:
        print("ℹ️ Ya hay un administrador: no se crea el inicial")
        return
    if db.query(User).filter_by(email=SUPERUSER_EMAIL).first():
        print(f"ℹ️ Ya existe un usuario con {SUPERUSER_EMAIL}")
        return

    # El repo es público: nunca una contraseña fija en el código
    SUPERUSER_PASSWORD = settings.superuser_password or secrets.token_urlsafe(12)

    # Crear usuario
    superuser = User(
        name=SUPERUSER_NAME,
        surname=SUPERUSER_SURNAME,
        email=SUPERUSER_EMAIL,
        password=get_password_hash(SUPERUSER_PASSWORD),
        role_id=admin_role.id,
        email_verified_at=None,
        gender=None,
        avatar=None,
        phone=None,
        type_document=None,
        n_document=None,
        branch_id=None,
    )

    db.add(superuser)
    db.commit()

    print(f"✅ Superusuario creado correctamente: {SUPERUSER_EMAIL}")
    # La de SUPERUSER_PASSWORD ya la conoce quien la puso: no va al log.
    # La generada sí, una vez: es la única forma de saberla.
    if not settings.superuser_password:
        print(f"   Contraseña generada (cámbiala al entrar): {SUPERUSER_PASSWORD}")


if __name__ == "__main__":
    db = SessionLocal()
    try:
        seed_superuser(db)
    finally:
        db.close()
