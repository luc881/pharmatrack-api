"""Visibilidad pública por grupo raíz (show_public)."""
from .utils import client
from .test_animals import _make_taxonomy, _create_animal


def test_hidden_root_group_disappears_from_public(auth_headers, db_session):
    # animal cuelga de root -> sub -> genus -> species; ocultar root debe cascada
    group, _sub, _genus, sp, _morph = _make_taxonomy(auth_headers)
    _create_animal(auth_headers, sp["id"])

    # visible por defecto: aparece en grupos y animales públicos
    groups = client.get("/api/v1/public/animals/groups").json()
    assert any(g["id"] == group["id"] for g in groups)
    animals = client.get("/api/v1/public/animals").json()["data"]
    assert any(a["species"]["id"] == sp["id"] for a in animals)

    # ocultar el grupo raíz
    res = client.put(f"/api/v1/animal-groups/{group['id']}",
                     json={"show_public": False}, headers=auth_headers)
    assert res.status_code == 200, res.text
    assert res.json()["show_public"] is False

    # ya no aparece en grupos ni en el listado público
    groups = client.get("/api/v1/public/animals/groups").json()
    assert not any(g["id"] == group["id"] for g in groups)
    animals = client.get("/api/v1/public/animals").json()["data"]
    assert not any(a["species"]["id"] == sp["id"] for a in animals)

    # el detalle por link directo tampoco debe mostrarlo (404)
    admin_animals = client.get("/api/v1/animals", headers=auth_headers,
                               params={"species_id": sp["id"]}).json()["data"]
    assert client.get(f"/api/v1/public/animals/{admin_animals[0]['id']}").status_code == 404

    # el admin sigue viéndolo todo
    admin = client.get("/api/v1/animals", headers=auth_headers).json()["data"]
    assert any(a["species"]["id"] == sp["id"] for a in admin)


def test_group_flags_menu_y_destacado_ya_no_existen(auth_headers):
    """«Visible» decide todo: si se ve, se vende y sale en el menu del sitio.
    «En el menu» y «Destacado» se quitaron (2026-12)."""
    group, _sub, _genus, _sp, _morph = _make_taxonomy(auth_headers)
    assert "feature_home" not in group and "show_in_nav" not in group

    for flag in ("feature_home", "show_in_nav"):
        res = client.put(f"/api/v1/animal-groups/{group['id']}",
                         json={flag: True}, headers=auth_headers)
        assert res.status_code == 422, res.text

    hit = next(g for g in client.get("/api/v1/public/animals/groups").json()
               if g["id"] == group["id"])
    assert "feature_home" not in hit and "show_in_nav" not in hit


def test_site_settings_roundtrip(auth_headers):
    # lectura pública (sin auth)
    res = client.get("/api/v1/settings/site")
    assert res.status_code == 200, res.text
    assert res.json()["show_category_browse"] is True

    # admin apaga la sección de explorar por categorías
    res = client.put("/api/v1/settings/site",
                     json={"show_category_browse": False}, headers=auth_headers)
    assert res.status_code == 200, res.text
    assert client.get("/api/v1/settings/site").json()["show_category_browse"] is False


def test_group_tree_keeps_flags(auth_headers):
    """El arbol debe traer show_public: se armaba campo por campo y se quedaba
    fuera, asi que el dashboard lo veia con su valor por defecto."""
    group, _sub, _genus, _sp, _morph = _make_taxonomy(auth_headers)
    client.put(f"/api/v1/animal-groups/{group['id']}", headers=auth_headers,
               json={"show_public": False})

    tree = client.get("/api/v1/animal-groups/tree", headers=auth_headers).json()
    root = next(g for g in tree if g["id"] == group["id"])
    assert root["show_public"] is False
    assert "show_in_nav" not in root and "feature_home" not in root
