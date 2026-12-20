"""Multi-business catalog and answer-engine registry.

Each child directory under ``BUSINESSES_DIR`` is a tenant identified by its
directory name and contains ``business_profile.json`` plus ``faq.json``.
The existing top-level files remain the default business for backwards
compatibility.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from answer_engine import AnswerEngine
from config import Settings, settings
from faq_store import Catalog, load_catalog


@dataclass(frozen=True)
class BusinessDefinition:
    id: str
    profile_path: Path
    faq_path: Path


class BusinessRegistry:
    """Resolve allow-listed business ids to isolated catalogs and engines."""

    def __init__(self, config: Settings = settings) -> None:
        self.config = config
        self._engines: dict[str, AnswerEngine] = {}

    def definitions(self) -> dict[str, BusinessDefinition]:
        default_catalog = load_catalog(
            faq_path=self.config.faq_path,
            profile_path=self.config.business_profile_path,
        )
        default_id = str(default_catalog.public.get("id") or "default")
        found = {
            default_id: BusinessDefinition(
                default_id, self.config.business_profile_path, self.config.faq_path
            ),
            "default": BusinessDefinition(
                default_id, self.config.business_profile_path, self.config.faq_path
            ),
        }
        root = self.config.businesses_dir
        if root.is_dir():
            for directory in root.iterdir():
                if not directory.is_dir() or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", directory.name.lower()):
                    continue
                profile = directory / "business_profile.json"
                faq = directory / "faq.json"
                if profile.is_file() and faq.is_file():
                    found[directory.name] = BusinessDefinition(directory.name, profile, faq)
        # Also support the checked-in demo convention used by the homepage:
        # business_profile.<slug>.json + faq.<slug>.json.
        for profile in self.config.base_dir.glob("business_profile.*.json"):
            suffix = profile.name.removeprefix("business_profile.").removesuffix(".json")
            faq = self.config.base_dir / f"faq.{suffix}.json"
            if faq.is_file() and re.fullmatch(r"[a-z0-9][a-z0-9_-]*", suffix.lower()):
                catalog = load_catalog(faq_path=faq, profile_path=profile)
                business_id = str(catalog.public.get("id") or suffix).strip().lower()
                found[business_id] = BusinessDefinition(business_id, profile, faq)
        return found

    def resolve(self, business_id: str | None = None) -> BusinessDefinition:
        definitions = self.definitions()
        key = (business_id or "default").strip().lower()
        try:
            return definitions[key]
        except KeyError as exc:
            raise ValueError("unknown business") from exc

    def catalog(self, business_id: str | None = None) -> Catalog:
        definition = self.resolve(business_id)
        return load_catalog(
            faq_path=definition.faq_path,
            profile_path=definition.profile_path,
        )

    def engine(self, business_id: str | None = None) -> AnswerEngine:
        definition = self.resolve(business_id)
        if definition.id not in self._engines:
            self._engines[definition.id] = AnswerEngine(catalog=self.catalog(definition.id))
        return self._engines[definition.id]


registry = BusinessRegistry()
