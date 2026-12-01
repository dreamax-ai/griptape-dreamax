"""Model descriptors shared by the live catalog and optional local seed catalog."""

import json
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Any, Literal

MediaType = Literal["image", "video"]
UNCONFIGURED_MODEL = "모델 목록을 새로고침하세요"
SETUP_MESSAGE = "DREAMAX_API_KEY 설정 후 모델 목록 새로고침을 누르세요."
NO_SELECTION = "None"


@dataclass(frozen=True)
class NamedResource:
    id: str
    name: str


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    input_schema: dict[str, Any] = field(default_factory=dict)
    reference_schema: dict[str, Any] = field(default_factory=dict)
    brand: str = ""


def load_models(media_type: MediaType) -> tuple[Model, ...]:
    data = json.loads(files(__package__).joinpath("models.json").read_text(encoding="utf-8"))
    models = []
    seen = set()
    for entry in data[media_type]:
        model_id, label = entry["id"], entry["label"]
        if not isinstance(model_id, str) or not model_id.strip() or model_id == UNCONFIGURED_MODEL:
            raise ValueError("Model IDs must be nonempty, documented DreamAX model IDs.")
        if not isinstance(label, str) or not label.strip() or model_id in seen:
            raise ValueError("Model labels must be nonempty and IDs must be unique within a media type.")
        seen.add(model_id)
        brand = entry.get("brand", "")
        models.append(Model(id=model_id, label=label, brand=brand if isinstance(brand, str) else ""))
    return tuple(models)
