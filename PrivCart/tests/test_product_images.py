"""Product pictures: bundled illustrations matched by SKU, shown across dashboards."""
from conftest import data, place_order, product_id


def rows(app, sql, params=()):
    with app.app_context():
        from database.db import query_all
        return [dict(r) for r in query_all(sql, params)]


def test_every_seeded_product_has_its_picture_and_files_are_served(app, customer):
    products = rows(app, "SELECT sku, name, image_url FROM products")
    assert len(products) == 28
    for p in products:
        assert p["image_url"] == f"/static/images/products/{p['sku'].lower()}.svg", p["sku"]
        r = customer.http.get(p["image_url"])
        assert r.status_code == 200 and r.mimetype == "image/svg+xml"
        assert p["name"].encode() in r.data  # each file is titled with its product


def test_existing_databases_are_backfilled(app):
    with app.app_context():
        from database.db import get_db
        from database.reference_data import ensure_product_images
        db = get_db()
        db.execute("UPDATE products SET image_url = NULL")
        db.commit()
        assert ensure_product_images(db) == 28
    assert all(p["image_url"] for p in rows(app, "SELECT image_url FROM products"))


def test_pictures_appear_in_store_product_cart_and_orders(app, customer, business):
    apples = product_id(app, "GB-APL")
    store = customer.get("/customer/").data.decode()
    assert '<img src="/static/images/products/gb-apl.svg" alt="Shimla Apples"' in store
    assert 'src="/static/images/products/gb-apl.svg"' in customer.get(f"/customer/products/{apples}").data.decode()
    customer.post("/api/cart/items", {"product_id": apples})
    assert "gb-apl.svg" in customer.get("/customer/cart").data.decode()
    assert data(customer.get("/api/cart"))["items"][0]["image_url"].endswith("gb-apl.svg")
    num = place_order(customer, [(product_id(app, "GB-BAN"), 1)])[0]["order_number"]
    assert "gb-ban.svg" in customer.get(f"/customer/orders/{num}").data.decode()
    assert "gb-ban.svg" in business.get(f"/business/orders/{num}").data.decode()
    assert "gb-apl.svg" in business.get("/business/inventory").data.decode()
    assert data(customer.get(f"/api/catalog/products/{apples}"))["image_url"].endswith("gb-apl.svg")


def test_new_products_without_a_picture_fall_back_to_the_initials_tile(business, customer):
    p = data(business.post("/api/business/products", {"name": "Dragon Fruit", "sku": "GB-DRG", "price": 150,
                                                     "unit": "1 pc", "stock": 5}))
    assert p["image_url"] is None
    page = customer.get(f"/customer/products/{p['id']}").data.decode()
    assert '<span class="mono-mark">DF</span>' in page
