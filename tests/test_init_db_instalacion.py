"""Otra instalación (SEED_CATALOG=false) arranca solo con permisos, roles,
sucursal y admin; el admin nunca usa una contraseña fija del código."""
from pharmatrack.config import settings
from pharmatrack.models.animals.orm import AnimalGroup
from pharmatrack.models.articles.orm import Article
from pharmatrack.models.product_categories.orm import ProductCategory
from pharmatrack.models.products.orm import Product
from pharmatrack.models.roles.orm import Role
from pharmatrack.models.users.orm import User
from pharmatrack.seeds import init_db as init_db_module
from pharmatrack.seeds.seed_superuser import pwd_context

from .utils import TestingSessionLocal


def _run(monkeypatch, password):
    monkeypatch.setattr(init_db_module, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(settings, "seed_catalog", False)
    monkeypatch.setattr(settings, "superuser_email", "admin@veterinaria.test")
    monkeypatch.setattr(settings, "superuser_password", password)
    init_db_module.init_db()


def test_sin_catalogo_solo_lo_indispensable(db_session, monkeypatch):
    _run(monkeypatch, "clave-de-prueba")

    assert db_session.query(Role).filter_by(name="admin").first()
    admin = db_session.query(User).filter_by(email="admin@veterinaria.test").one()
    assert pwd_context.verify("clave-de-prueba", admin.password)
    for model in (ProductCategory, AnimalGroup, Product, Article):
        assert db_session.query(model).count() == 0, model.__name__


def test_admin_sin_contrasena_genera_una_al_azar(db_session, monkeypatch):
    _run(monkeypatch, "")

    admin = db_session.query(User).filter_by(email="admin@veterinaria.test").one()
    assert not pwd_context.verify("1278972", admin.password)


def test_redeploy_no_prende_lo_que_se_apago(db_session, monkeypatch):
    """Cada deploy corre init_db: lo que el admin apagó o borró se queda así."""
    from pharmatrack.seeds.seed_products_insumos import seed_insumos

    seed_insumos(db_session)  # catálogo ya poblado, como en producción
    db_session.query(Product).update({Product.show_online: False})
    db_session.commit()

    monkeypatch.setattr(init_db_module, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(settings, "seed_catalog", True)
    init_db_module.init_db()

    db_session.expire_all()
    assert db_session.query(Product).filter(Product.show_online.is_(True)).count() == 0
    assert db_session.query(Article).count() == 0  # artículos borrados no regresan


def test_redeploy_no_recrea_grupos_de_animales(db_session, monkeypatch):
    """Los grupos se manejan en el dashboard: un deploy no crea los del seed
    (recreaba los borrados o movidos, y con 2 workers los duplicaba)."""
    monkeypatch.setattr(init_db_module, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(settings, "seed_catalog", True)
    monkeypatch.setattr(settings, "superuser_password", "clave-de-prueba")
    init_db_module.init_db()

    assert db_session.query(AnimalGroup).count() == 0
