"""
pharmatrack/seeds/init_db.py

Master runner — executes all seeders in the correct dependency order.

Usage:
    python -m pharmatrack.seeds.init_db
"""
from sqlalchemy.orm import Session
from pharmatrack.db.session import SessionLocal

from pharmatrack.seeds.seed_permissions import seed_permissions
from pharmatrack.seeds.seed_roles import seed_roles
from pharmatrack.seeds.seed_product_categories import seed_product_categories
from pharmatrack.seeds.seed_superuser import seed_superuser
from pharmatrack.seeds.seed_branches import seed_branches
from pharmatrack.seeds.seed_animal_groups import seed_animal_groups
from pharmatrack.config import settings


def init_db():
    """Ejecuta todos los seeders del proyecto en orden correcto."""
    db: Session = SessionLocal()
    try:
        print("\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        print("  🌱 Inicializando base de datos")
        print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n")

        # ── Seguridad ─────────────────────────────
        print("🔐 Permisos...")
        new_permissions = seed_permissions(db)

        print("\n👥 Roles...")
        seed_roles(db, new_permissions)

        # ── Configuración base ────────────────────
        print("\n🏪 Sucursales...")
        seed_branches(db)

        print("\n👤 Superusuario...")
        seed_superuser(db)

        # Todo lo de abajo es el catálogo de Opuntia Den (categorías de farmacia,
        # grupos de animales, productos, insumos, artículos). Otra instalación
        # (otro cliente) arranca solo con lo de arriba.
        if not settings.seed_catalog:
            print("\n📦 SEED_CATALOG=false — catálogo de ejemplo omitido\n")
            return

        # ── Catálogo ──────────────────────────────
        print("\n📂 Categorías de productos...")
        seed_product_categories(db)

        print("\n🕷️ Grupos de animales...")
        seed_animal_groups(db)

        # Los animales de ejemplo NO se siembran en el arranque: recreaban en cada
        # deploy las especies placeholder que se borran desde el dashboard. Para
        # una BD nueva, correr a mano: python -m pharmatrack.seeds.seed_animals

        # ponytail: los seeders de productos escanean un catálogo de ~11k líneas
        # registro por registro; solo tiene sentido en una BD vacía.
        from pharmatrack.models.products.orm import Product
        if db.query(Product.id).first() is not None:
            print("\n📦 Catálogo ya poblado — seeders de productos omitidos")
        else:
            # Imports locales: evita parsear los JSON gigantes cuando se omiten
            from pharmatrack.seeds.seed_products_alimentos import seed_golosinas
            from pharmatrack.seeds.seed_products_otros import seed_otros
            from pharmatrack.seeds.seed_products_saludybelleza import seed_salud_belleza
            from pharmatrack.seeds.seed_products_serviciosmedicos import seed_servicios_medicos
            from pharmatrack.seeds.seed_products_material_curacion import seed_material_curacion
            from pharmatrack.seeds.seed_products_suplementos import seed_suplementos
            from pharmatrack.seeds.seed_products_medicamentos import seed_medicamentos

            print("\n💊 Medicamentos...")
            seed_medicamentos(db)

            print("\n🧴 Suplementos...")
            seed_suplementos(db)

            print("\n🍬 Alimentos y bebidas...")
            seed_golosinas(db)

            print("\n🩹 Material de curación...")
            seed_material_curacion(db)

            print("\n💄 Salud y belleza...")
            seed_salud_belleza(db)

            print("\n🔧 Miscelánea y hogar...")
            seed_otros(db)

            print("\n🏥 Servicios farmacéuticos...")
            seed_servicios_medicos(db)

            # Insumos y artículos de ejemplo: solo en una BD nueva. Antes corrían en
            # cada deploy y volvían a prender «En el sitio» (y a crear lo borrado).
            from pharmatrack.seeds.seed_products_insumos import seed_insumos
            print("\n🪨 Insumos para terrario...")
            seed_insumos(db)

            from pharmatrack.seeds.seed_articles import seed_articles
            print("\n📝 Artículos...")
            seed_articles(db)

        print("\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        print("  ✅ Base de datos inicializada correctamente")
        print("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n")

    except Exception as e:
        db.rollback()
        print(f"\n❌ Error durante el seeding: {e}")
        raise
    finally:
        db.close()


if __name__ == "__main__":
    init_db()