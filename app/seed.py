from . import db
from .models import ItemOption, MenuItem

SOUPS = ["Light soup", "Abunuabunu", "Palm nut soup", "Groundnut soup"]


def seed_menu():
    """First-run menu taken from the Chopora flyer. Prices are the 'starting from' prices."""
    if MenuItem.query.first():
        return
    rows = [
        ("Plain Rice & Stew", "Served with stew, gravy or palava sauce.", "Rice", 5000, "img/rice-stew.jpg",
         ["Stew", "Gravy", "Palava sauce"]),
        ("Fried Rice", "", "Rice", 5000, None, []),
        ("Jollof Rice", "", "Rice", 5000, None, []),
        ("Waakye", "", "Local dishes", 5000, None, []),
        ("Tuo Zaafi (TZ)", "", "Local dishes", 5000, "img/tuo-zaafi.jpg", []),
        ("Banku & Okra Stew", "", "Local dishes", 5000, None, []),
        ("Rice Balls", "", "Local dishes", 5000, None, []),
        ("Fufu", "Choose your soup.", "Fufu & soup", 6000, "img/fufu.jpg", SOUPS),
    ]
    for i, (name, desc, cat, price, img, opts) in enumerate(rows):
        item = MenuItem(name=name, description=desc, category=cat, base_price=price,
                        image=img, sort=i * 10)
        item.options = [ItemOption(label=o, extra_price=0) for o in opts]
        db.session.add(item)
    db.session.commit()
