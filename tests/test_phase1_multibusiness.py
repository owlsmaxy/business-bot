import json
from dataclasses import replace

import businesses
import router
from config import settings


def _write_business(root, name, business_id):
    directory = root / business_id
    directory.mkdir()
    (directory / "business_profile.json").write_text(
        json.dumps({"public": {"id": business_id, "name": name, "menu": []}, "private": {}}),
        encoding="utf-8",
    )
    (directory / "faq.json").write_text(json.dumps({"entries": []}), encoding="utf-8")


def test_registry_keeps_business_catalogs_isolated(tmp_path):
    _write_business(tmp_path, "Blue Cafe", "blue-cafe")
    _write_business(tmp_path, "Green Salon", "green-salon")
    config = replace(settings, businesses_dir=tmp_path)
    registry = businesses.BusinessRegistry(config)

    assert registry.catalog("blue-cafe").name == "Blue Cafe"
    assert registry.catalog("green-salon").name == "Green Salon"
    assert registry.engine("blue-cafe") is registry.engine("blue-cafe")


def test_business_scopes_are_distinct():
    assert router.scoped_channel("web", "blue-cafe") == "web:blue-cafe"
    assert router.scoped_channel("web", "green-salon") == "web:green-salon"
    assert router.scoped_channel("web") == "web"
