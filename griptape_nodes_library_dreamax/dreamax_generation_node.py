"""Shared model selection, asynchronous execution, secrets and status handling."""

import asyncio
import os
import re
from collections.abc import Callable
from copy import copy
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlsplit
from uuid import uuid4

from griptape.artifacts import BaseArtifact, ImageArtifact, ImageUrlArtifact, VideoUrlArtifact
from griptape_nodes.common.macro_parser import ParsedMacro
from griptape_nodes.exe_types.core_types import (
    NodeMessageResult,
    Parameter,
    ParameterGroup,
    ParameterList,
    ParameterMode,
)
from griptape_nodes.exe_types.node_types import SuccessFailureNode
from griptape_nodes.exe_types.param_components.project_file_parameter import ProjectFileParameter
from griptape_nodes.exe_types.param_types.parameter_bool import ParameterBool
from griptape_nodes.exe_types.param_types.parameter_dict import ParameterDict
from griptape_nodes.exe_types.param_types.parameter_float import ParameterFloat
from griptape_nodes.exe_types.param_types.parameter_int import ParameterInt
from griptape_nodes.exe_types.param_types.parameter_string import ParameterString
from griptape_nodes.files.file import File
from griptape_nodes.retained_mode.events.project_events import MacroPath
from griptape_nodes.retained_mode.events.static_file_events import (
    CreateStaticFileDownloadUrlFromPathRequest,
    CreateStaticFileDownloadUrlResultSuccess,
)
from griptape_nodes.retained_mode.griptape_nodes import GriptapeNodes
from griptape_nodes.traits.button import Button
from griptape_nodes.traits.options import Options

from griptape_nodes_library_dreamax.models import (
    NO_SELECTION,
    SETUP_MESSAGE,
    UNCONFIGURED_MODEL,
    MediaType,
    Model,
    NamedResource,
    load_models,
)
from griptape_nodes_library_dreamax.parallel_generation import GenerationJob, job_key, run_jobs
from griptape_nodes_library_dreamax.provider import (
    DreamAXConfigurationError,
    DreamAXProvider,
    GenerationRequest,
    GenerationResult,
    redact,
    validate_media_url,
)


class DreamAXGenerationNode(SuccessFailureNode):
    COUNT_PARAMETER_KEYS = frozenset({"batch_count", "generation_count", "num_images", "num_videos"})
    WIDTH_PARAMETER_KEYS = frozenset({"width", "width_px", "image_width"})
    HEIGHT_PARAMETER_KEYS = frozenset({"height", "height_px", "image_height"})
    API_KEY_NAME = "DREAMAX_API_KEY"
    MEDIA_TYPE: ClassVar[MediaType]
    REQUEST_STRING_FIELDS: ClassVar[tuple[str, ...]] = (
        "idempotency_key",
        "resume_job_id",
    )

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.category = self.MEDIA_TYPE
        self._models = load_models(self.MEDIA_TYPE)
        self._provider: DreamAXProvider | None = None
        self._schema_parameters: dict[str, str] = {}
        self._required_schema_fields: set[str] = set()
        self._reference_items_used = False
        self._reference_rules: dict[str, Any] = {"media_types": (), "minimum": 0, "maximum": None, "roles": ()}
        self._catalogs: dict[str, tuple[NamedResource, ...]] = {
            "project_id": (),
            "project_board_id": (),
            "project_task_id": (),
        }
        self._refreshing_project_catalog = False
        self._generation_count_explicit = False
        self._add_model_parameters()
        self.add_parameter(
            ParameterInt(
                name="generation_count",
                display_name="Generation Count",
                default_value=1,
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                traits={Options(choices=[1, 2, 3, 4, 5], show_search=False)},
                accept_any=False,
                tooltip="Number of independent generation jobs (1–5). Each job is billed separately.",
            )
        )
        self._add_prompt_parameters()
        self._add_reference_parameters()
        self._add_project_parameters()
        self._add_execution_parameters()

    def _add_model_parameters(self) -> None:
        choices = self._model_choices()
        self.add_parameter(
            ParameterString(
                name="model",
                display_name="Model",
                default_value=choices[0],
                tooltip="DreamAX 모델 이름. API 요청에는 해당 model_id가 자동으로 사용됩니다. "
                + (", ".join(f"{m.label} ({m.id})" for m in self._models) or SETUP_MESSAGE),
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                traits={
                    Options(choices=choices, show_search=True),
                    Button(
                        label="",
                        icon="list-restart",
                        size="icon",
                        tooltip="Refresh Models",
                        on_click=self._refresh_models,
                    ),
                },
                accept_any=False,
            )
        )
        self.get_parameter_by_name("model")._ui_options.update(self._model_dropdown_ui_options())
        self.add_parameter(
            ParameterDict(
                name="model_schema",
                default_value={},
                tooltip="선택한 모델의 입력·레퍼런스 규격",
                allowed_modes={ParameterMode.PROPERTY},
                settable=False,
            )
        )
        self.get_parameter_by_name("model_schema").hide = True

    def _add_prompt_parameters(self) -> None:
        self.add_parameter(
            ParameterString(
                name="prompt",
                display_name="prompt",
                default_value="",
                tooltip="생성할 내용을 설명하세요.",
                multiline=True,
                # Full-width mode inherits the node background instead of the input theme.
                ui_options={"is_full_width": False},
                placeholder_text="Enter prompt...",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                accept_any=False,
            )
        )
        self.add_parameter(
            ParameterDict(
                name="model_parameters",
                default_value={},
                tooltip="고급 API params. 자동 생성된 모델별 파라미터와 병합되며 같은 key는 여기 값이 우선합니다.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                accept_any=False,
            )
        )
        self.get_parameter_by_name("model_parameters").hide = True

    def _add_reference_parameters(self) -> None:
        self.add_parameter(
            ParameterList(
                name="references",
                display_name="Input Images",
                input_types=["ImageArtifact", "ImageUrlArtifact", "VideoUrlArtifact", "dict"],
                default_value=[],
                collapsed=False,
                tooltip=(
                    "이미지/비디오 Artifact를 연결하면 자동 업로드합니다. "
                    "기존 reference_id 목록과 DreamAX media_id도 지원합니다."
                ),
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
            )
        )
        self.add_parameter(
            ParameterString(
                name="reference_role",
                display_name="Reference Role (Optional)",
                default_value="",
                tooltip="직접 연결한 레퍼런스의 역할(선택). 예: first_frame, last_frame.",
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                traits={Options(choices=[""], show_search=True)},
                accept_any=False,
            )
        )
        self.get_parameter_by_name("reference_role").hide = True

    def _add_project_parameters(self) -> None:
        project_group = ParameterGroup(name="Project")
        self.add_node_element(project_group)
        for name, tooltip in {
            "project_id": "DreamAX 프로젝트 이름. API 요청에는 project_id가 자동으로 사용됩니다.",
            "project_board_id": "DreamAX 보드 이름(선택). API 요청에는 project_board_id가 자동으로 사용됩니다.",
            "project_task_id": "DreamAX 태스크 이름(선택). API 요청에는 project_task_id가 자동으로 사용됩니다.",
        }.items():
            traits = {Options(choices=[NO_SELECTION], show_search=True)}
            if name == "project_id":
                traits.add(
                    Button(
                        label="",
                        icon="list-restart",
                        size="icon",
                        tooltip="Refresh Projects, Boards & Tasks",
                        on_click=self._refresh_projects,
                    )
                )
            parameter = ParameterString(
                name=name,
                default_value=NO_SELECTION,
                display_name={"project_id": "Project", "project_board_id": "Board", "project_task_id": "Task"}[name],
                tooltip=tooltip,
                allowed_modes={ParameterMode.PROPERTY},
                traits=traits,
                accept_any=False,
            )
            parameter.parent_element_name = project_group.name
            self.add_parameter(parameter)

    def _add_execution_parameters(self) -> None:
        self.add_parameter(
            Parameter(
                name="resume_job_ids",
                type="list[str]",
                input_types=["list[str]", "list"],
                default_value=[],
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
            )
        )
        self.get_parameter_by_name("resume_job_ids").hide = True
        for name, tooltip in {
            "idempotency_key": "중복 생성 방지 키. 비우면 실행마다 새 키를 만듭니다.",
            "resume_job_id": "기존 작업 ID를 넣으면 새 생성 없이 조회만 수행합니다.",
        }.items():
            self.add_parameter(
                ParameterString(
                    name=name,
                    default_value="",
                    tooltip=tooltip,
                    allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                    accept_any=False,
                )
            )
            self.get_parameter_by_name(name).hide = True
        self.add_parameter(
            ParameterInt(
                name="timeout",
                default_value=1800,
                tooltip="전체 생성 대기 제한 시간(초). 기본 1800초(30분). 서버 작업 취소와는 별개입니다.",
                min_val=1,
                max_val=86400,
                validate_min_max=True,
                allowed_modes={ParameterMode.INPUT, ParameterMode.PROPERTY},
                accept_any=False,
            )
        )

    def _get_provider(self) -> DreamAXProvider:
        return self._provider or DreamAXProvider()

    def _auto_refresh_catalogs(self) -> None:
        """Load available choices when credentials exist; keep the node usable on failure."""
        try:
            self._get_api_key()
        except DreamAXConfigurationError:
            return
        projects = self._refresh_projects(None, None)
        models = self._refresh_models(None, None)
        failures = [str(result.details) for result in (projects, models) if not result.success]
        if failures:
            self._set_status_results(
                was_successful=False, result_details="목록 자동 조회 실패: " + " / ".join(failures)
            )

    def after_settings_changed(self, **kwargs: Any) -> None:
        super().after_settings_changed(**kwargs)
        self._auto_refresh_catalogs()

    def _model_choices(self) -> list[str]:
        return [model.label for model in self._models] or [UNCONFIGURED_MODEL]

    def _model_dropdown_ui_options(self) -> dict[str, Any]:
        if not self._models:
            data = [{"name": UNCONFIGURED_MODEL, "label": UNCONFIGURED_MODEL}]
        else:
            data = [
                {
                    "name": model.label,
                    "label": model.label,
                    **({"subtitle": model.brand} if model.brand else {}),
                }
                for model in self._models
            ]
        return {"data": data, "dropdown_row_subtitles": True}

    def _selected_model(self, value: Any | None = None) -> Model | None:
        selected = self.get_parameter_value("model") if value is None else value
        # Accept IDs as well so workflows saved by earlier library versions keep working.
        return next((model for model in self._models if selected in {model.label, model.id}), None)

    @staticmethod
    def _resource_choices(resources: tuple[NamedResource, ...]) -> list[str]:
        choices = [NO_SELECTION]
        counts: dict[str, int] = {}
        for resource in resources:
            counts[resource.name] = counts.get(resource.name, 0) + 1
            suffix = f" ({counts[resource.name]})" if counts[resource.name] > 1 else ""
            choices.append(f"{resource.name}{suffix}")
        return choices

    def _selected_resource(self, name: str, value: Any | None = None) -> NamedResource | None:
        selected = self.get_parameter_value(name) if value is None else value
        if selected == NO_SELECTION:
            return None
        choices = self._resource_choices(self._catalogs[name])
        for resource, label in zip(self._catalogs[name], choices[1:], strict=True):
            if selected in {resource.id, label}:
                return resource
        return None

    def _set_resource_choices(self, name: str, resources: tuple[NamedResource, ...]) -> None:
        previous = self._selected_resource(name)
        self._catalogs[name] = resources
        choices = self._resource_choices(resources)
        parameter = self.get_parameter_by_name(name)
        for trait in parameter.find_elements_by_type(Options):
            trait.choices = choices
        selected = next(
            (
                label
                for resource, label in zip(resources, choices[1:], strict=True)
                if previous and resource.id == previous.id
            ),
            choices[0],
        )
        self.set_parameter_value(name, selected)

    def _refresh_project_children(self, key: str) -> None:
        project = self._selected_resource("project_id")
        if project is None:
            self._set_resource_choices("project_board_id", ())
            self._set_resource_choices("project_task_id", ())
            return
        provider = self._get_provider()
        boards = provider.list_project_boards(project.id, api_key=key)
        self._set_resource_choices("project_board_id", boards)
        board = self._selected_resource("project_board_id")
        tasks = provider.list_project_tasks(project.id, api_key=key, project_board_id=board.id if board else "")
        self._set_resource_choices("project_task_id", tasks)

    def _refresh_projects(self, _button: Any, _details: Any) -> NodeMessageResult:
        key = ""
        try:
            key = self._get_api_key()
            self._refreshing_project_catalog = True
            projects = self._get_provider().list_projects(api_key=key)
            self._set_resource_choices("project_id", projects)
            self._refresh_project_children(key)
            return NodeMessageResult(success=True, details=f"사용 가능한 프로젝트 {len(projects)}개")
        except Exception as error:
            return NodeMessageResult(success=False, details=str(redact(str(error), key)))
        finally:
            self._refreshing_project_catalog = False

    def _refresh_models(self, _button: Any, _details: Any) -> NodeMessageResult:
        key = ""
        try:
            key = self._get_api_key()
            project = self._selected_resource("project_id")
            models = self._get_provider().list_models(
                self.MEDIA_TYPE, api_key=key, project_id=project.id if project else ""
            )
            current_model = self._selected_model()
            self._models = models
            choices = self._model_choices()
            parameter = self.get_parameter_by_name("model")
            parameter.tooltip = ", ".join(f"{m.label} ({m.id})" for m in models) or SETUP_MESSAGE
            selected = next(
                (model.label for model in models if current_model and model.id == current_model.id), choices[0]
            )
            parameter._ui_options.update(self._model_dropdown_ui_options())
            self._update_option_choices("model", choices, selected)
            return NodeMessageResult(success=True, details=f"사용 가능한 {self.MEDIA_TYPE} 모델 {len(models)}개")
        except Exception as error:
            return NodeMessageResult(success=False, details=str(redact(str(error), key)))

    def _update_model_schema(self) -> None:
        model = self._selected_model()
        schema = {"input_schema": model.input_schema, "reference_schema": model.reference_schema} if model else {}
        self.set_parameter_value("model_schema", schema)
        self._rebuild_schema_parameters(model.input_schema if model else {})
        self._update_reference_schema(model.input_schema if model else {}, model.reference_schema if model else {})

    @staticmethod
    def _reference_schema_rules(input_schema: dict[str, Any], reference_schema: dict[str, Any]) -> dict[str, Any]:
        def dictionaries(value: Any) -> list[dict[str, Any]]:
            if isinstance(value, dict):
                return [value, *(item for child in value.values() for item in dictionaries(child))]
            if isinstance(value, (list, tuple)):
                return [item for child in value for item in dictionaries(child)]
            return []

        input_containers = dictionaries(input_schema)
        containers = dictionaries(reference_schema)
        collection_containers = [reference_schema]
        for container in containers:
            if isinstance(container.get("references"), dict):
                collection_containers.append(container["references"])
        media_types: list[str] = []
        roles: list[str] = []
        minimum = 0
        counts = [
            container["input_count"]
            for container in input_containers
            if isinstance(container.get("input_count"), int)
            and not isinstance(container["input_count"], bool)
            and container["input_count"] >= 0
        ]
        maximum = min(counts) if counts else None
        for container in containers:
            media_values = []
            for key in ("allowed_media_types", "media_types", "accepted_media_types", "allowed_types", "types"):
                values = container.get(key)
                if isinstance(values, (list, tuple)):
                    media_values.extend(values)
            for key in ("media_type", "mediaType", "input_type", "inputType"):
                definition = container.get(key)
                values = definition.get("enum") if isinstance(definition, dict) else None
                if isinstance(values, (list, tuple)):
                    media_values.extend(values)
            for value in media_values:
                normalized = str(value).strip().casefold()
                media_type = "image" if "image" in normalized else "video" if "video" in normalized else ""
                if media_type and media_type not in media_types:
                    media_types.append(media_type)
            for key in ("roles", "allowed_roles", "reference_roles", "role"):
                values = container.get(key)
                if key == "role":
                    values = values.get("enum") if isinstance(values, dict) else None
                if isinstance(values, (list, tuple)):
                    roles.extend(value.strip() for value in values if isinstance(value, str) and value.strip())
            # Only collection bounds count references; item fields such as
            # position.minimum/maximum describe a different constraint.
            collection = any(container is candidate for candidate in collection_containers)
            minimum_keys = ("min_references", "min_items", "minItems", "minimum") if collection else ()
            maximum_keys = ("max_references", "max_items", "maxItems", "maximum") if collection else ()
            for key in minimum_keys:
                value = container.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    minimum = max(minimum, value)
            for key in maximum_keys:
                value = container.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    maximum = value if maximum is None else min(maximum, value)
        return {
            "media_types": tuple(media_types),
            "minimum": minimum,
            "maximum": maximum,
            "roles": tuple(dict.fromkeys(roles)),
        }

    def _update_reference_schema(self, input_schema: dict[str, Any], reference_schema: dict[str, Any]) -> None:
        self._reference_rules = self._reference_schema_rules(input_schema, reference_schema)
        roles = self._reference_rules["roles"]
        role_parameter = self.get_parameter_by_name("reference_role")
        for trait in role_parameter.find_elements_by_type(Options):
            trait.choices = ["", *roles]
        role_parameter.update_ui_options_key("simple_dropdown", ["", *roles])
        if self.get_parameter_value("reference_role") not in roles:
            self.set_parameter_value("reference_role", "")
        reference_parameter = self.get_parameter_by_name("references")
        references_disabled = self._reference_rules["maximum"] == 0
        media_types = self._reference_rules["media_types"] or ("image", "video")
        input_types = []
        if "image" in media_types:
            input_types.extend(["ImageArtifact", "ImageUrlArtifact"])
        if "video" in media_types:
            input_types.append("VideoUrlArtifact")
        input_types.append("dict")
        reference_parameter.input_types = input_types
        # The runtime exposes max_items as read-only; update its stored bound
        # without rebuilding the container and destroying existing connections.
        reference_parameter._max_items = self._reference_rules["maximum"]
        reference_parameter.display_name = (
            "Input Images"
            if media_types == ("image",) or self.MEDIA_TYPE == "image"
            else "Input Videos"
            if media_types == ("video",)
            else "Input Media"
        )
        modes = {ParameterMode.PROPERTY} if references_disabled else {ParameterMode.INPUT, ParameterMode.PROPERTY}
        reference_parameter.allowed_modes = modes
        for child in reference_parameter.get_child_parameters():
            child.allowed_modes = modes
        reference_parameter.hide = references_disabled
        role_parameter.hide = references_disabled or not roles
        details = []
        if media_types := self._reference_rules["media_types"]:
            details.append("허용: " + ", ".join(media_types))
        if maximum := self._reference_rules["maximum"]:
            details.append(f"최대 {maximum}개")
        if minimum := self._reference_rules["minimum"]:
            details.append(f"최소 {minimum}개")
        reference_parameter.tooltip = (
            " / ".join(details)
            if details
            else (
                "이미지/비디오 Artifact를 연결하면 자동 업로드합니다. "
                "기존 reference_id 목록과 DreamAX media_id도 지원합니다."
            )
        )

    @staticmethod
    def _normalize_schema_field(field: dict[str, Any]) -> dict[str, Any]:
        nested = field.get("schema")
        normalized = {**nested, **field} if isinstance(nested, dict) else dict(field)
        normalized.pop("schema", None)
        field_type = normalized.get("type")
        if isinstance(field_type, (list, tuple)):
            normalized["type"] = next(
                (value for value in field_type if isinstance(value, str) and value.casefold() != "null"),
                "string",
            )
        return normalized

    @classmethod
    def _schema_fields(cls, schema: dict[str, Any]) -> list[dict[str, Any]]:
        for container_name in ("fields", "parameters", "params"):
            fields = schema.get(container_name)
            if isinstance(fields, list):
                return [cls._normalize_schema_field(field) for field in fields if isinstance(field, dict)]
            if isinstance(fields, dict):
                return [
                    cls._normalize_schema_field(
                        {"key": key, **(definition if isinstance(definition, dict) else {"options": definition})}
                    )
                    for key, definition in fields.items()
                    if isinstance(key, str)
                ]
        properties = schema.get("properties")
        if isinstance(properties, dict):
            required = schema.get("required") if isinstance(schema.get("required"), list) else []
            return [
                cls._normalize_schema_field({"key": key, **definition, "required": key in required})
                for key, definition in properties.items()
                if isinstance(key, str) and isinstance(definition, dict)
            ]
        metadata_keys = {"required", "prompt_max_chars", "title", "description", "type", "$schema"}
        return [
            cls._normalize_schema_field(
                {"key": key, **(definition if isinstance(definition, dict) else {"options": definition})}
            )
            for key, definition in schema.items()
            if isinstance(key, str) and key not in metadata_keys and isinstance(definition, (dict, list, tuple))
        ]

    @staticmethod
    def _field_key(field: dict[str, Any]) -> str | None:
        key = field.get("key") or field.get("name") or field.get("id") or field.get("parameter")
        return key if isinstance(key, str) and key.strip() else None

    @staticmethod
    def _field_choices(field: dict[str, Any]) -> list[Any]:
        choices = next(
            (
                field[key]
                for key in ("enum", "choices", "options", "allowed_values", "values", "supported_values")
                if field.get(key) is not None
            ),
            None,
        )
        if choices is None and isinstance(field.get("oneOf"), list):
            choices = [
                choice.get("const") for choice in field["oneOf"] if isinstance(choice, dict) and "const" in choice
            ]
        if isinstance(choices, dict):
            choices = list(choices)
        if not isinstance(choices, (list, tuple)):
            return []
        values = []
        for choice in choices:
            if isinstance(choice, dict):
                choice = choice.get("value", choice.get("id", choice.get("key")))
            if choice is not None and choice not in values:
                values.append(choice)
        return values

    @staticmethod
    def _schema_field_type(field: dict[str, Any], choices: list[Any]) -> str:
        """Infer a native parameter type without changing the server's choices."""
        raw_type = field.get("type") or field.get("data_type")
        type_source = choices[0] if choices else field.get("default", field.get("default_value"))
        if raw_type is None:
            if isinstance(type_source, bool):
                raw_type = "boolean"
            elif isinstance(type_source, int):
                raw_type = "integer"
            elif isinstance(type_source, float):
                raw_type = "number"
            elif isinstance(type_source, list):
                raw_type = "array"
            elif isinstance(type_source, dict):
                raw_type = "object"
        field_type = str(raw_type or "string").lower()
        if field_type in {"select", "dropdown", "choice", "enum"} and choices:
            if all(isinstance(choice, bool) for choice in choices):
                field_type = "boolean"
            elif all(isinstance(choice, int) and not isinstance(choice, bool) for choice in choices):
                field_type = "integer"
            elif all(isinstance(choice, (int, float)) and not isinstance(choice, bool) for choice in choices):
                field_type = "number"
            else:
                field_type = "string"
        return field_type

    def _parameter_for_schema_field(self, field: dict[str, Any], name: str) -> Parameter:
        choices = self._field_choices(field)
        field_type = self._schema_field_type(field, choices)
        default = field.get("default", field.get("default_value", choices[0] if choices else None))
        description = field.get("description") or field.get("tooltip") or f"DreamAX 모델 파라미터: {name}"
        display_name = field.get("label") or field.get("title") or name
        if not (field.get("label") or field.get("title")) or re.search(r"[가-힣]", str(display_name)):
            display_name = {
                "duration": "Duration (seconds)",
                "duration_seconds": "Duration (seconds)",
                "fps": "Frame Rate (FPS)",
                "frame_rate": "Frame Rate (FPS)",
                "resolution": "Resolution",
                "aspect_ratio": "Aspect Ratio",
                "generate_audio": "Generate Audio",
                "batch_count": "Generation Count",
                "generation_count": "Generation Count",
                "num_images": "Generation Count",
                "num_videos": "Generation Count",
            }.get(name, name.replace("_", " ").title())
        traits = {Options(choices=choices, show_search=True)} if choices else None
        common = {
            "name": f"dreamax_param__{name}",
            "display_name": str(display_name),
            "tooltip": str(description),
            "default_value": default,
            "allowed_modes": {ParameterMode.INPUT, ParameterMode.PROPERTY},
            "traits": traits,
            "accept_any": False,
        }
        minimum = field.get("minimum", field.get("min"))
        maximum = field.get("maximum", field.get("max"))
        is_generation_count = name.casefold() in {"batch_count", "generation_count", "num_images", "num_videos"}
        if is_generation_count:
            field_type = "integer"
            minimum = max(1, minimum) if minimum is not None else 1
            maximum = min(5, maximum) if maximum is not None else 5
            choices = [
                count for count in range(1, 6) if minimum <= count <= maximum and (not choices or count in choices)
            ]
            if not choices:
                raise ValueError("이 모델은 1~5 범위의 생성 개수를 지원하지 않습니다.")
            common["traits"] = {Options(choices=choices, show_search=False)}
            if isinstance(default, bool) or default not in choices:
                common["default_value"] = choices[0]

        def validate_range(_parameter: Parameter, value: Any) -> None:
            if value is None:
                return
            if is_generation_count:
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ValueError("생성 개수는 정수여야 합니다.")
                if choices and value not in choices:
                    raise ValueError("이 모델에서 지원하지 않는 생성 개수입니다.")
            if minimum is not None and value < minimum:
                raise ValueError(f"{name} 값은 {minimum} 이상이어야 합니다.")
            if maximum is not None and value > maximum:
                raise ValueError(f"{name} 값은 {maximum} 이하여야 합니다.")

        if minimum is not None or maximum is not None:
            common["validators"] = [validate_range]
        if field_type in {"integer", "int"}:
            return ParameterInt(
                **common,
                min_val=minimum,
                max_val=maximum,
                validate_min_max=is_generation_count and maximum is not None,
            )
        if field_type in {"number", "float", "double"}:
            return ParameterFloat(
                **common,
                min_val=minimum,
                max_val=maximum,
            )
        if field_type in {"boolean", "bool"}:
            return ParameterBool(**common)
        if field_type in {"array", "list"}:
            return Parameter(type="list", input_types=["list"], output_type="list", **common)
        if field_type in {"object", "dict", "json"}:
            return ParameterDict(**common)
        multiline = bool(field.get("multiline"))
        return ParameterString(**common, multiline=multiline, is_full_width=multiline)

    def _rebuild_schema_parameters(self, schema: dict[str, Any]) -> None:
        previous = {
            key: self.get_parameter_value(parameter_name)
            for key, parameter_name in self._schema_parameters.items()
            if self.get_parameter_by_name(parameter_name) is not None
        }
        for parameter_name in self._schema_parameters.values():
            self.remove_parameter_element_by_name(parameter_name)
        self._schema_parameters = {}
        self._required_schema_fields = set()
        for field in self._schema_fields(schema):
            key = self._field_key(field)
            if key is None:
                continue
            if key.casefold() in self.COUNT_PARAMETER_KEYS:
                legacy = self.parameter_values.get(f"dreamax_param__{key}", previous.get(key))
                if not self._generation_count_explicit and type(legacy) is int and 1 <= legacy <= 5:
                    self.set_parameter_value("generation_count", legacy)
                continue
            if (
                key.casefold() in self.WIDTH_PARAMETER_KEYS | self.HEIGHT_PARAMETER_KEYS
                and field.get("required") is not True
            ):
                continue
            parameter = self._parameter_for_schema_field(field, key)
            self.add_parameter(parameter)
            self._schema_parameters[key] = parameter.name
            if field.get("required") is True:
                self._required_schema_fields.add(key)
            if key in previous:
                self.set_parameter_value(parameter.name, previous[key])
        if self.get_parameter_by_name("generation_count") is not None:
            priority = {
                key: rank
                for rank, keys in enumerate(
                    (
                        ("resolution_level", "resolution", "res"),
                        ("ratio", "aspect_ratio"),
                        ("output_format",),
                        ("generation_count", "batch_count", "num_images", "num_videos"),
                    )
                )
                for key in keys
            }
            option_names = [
                self._schema_parameters[key]
                for key in sorted(self._schema_parameters, key=lambda key: priority.get(key.casefold(), 4))
            ]
            count_index = next(
                (
                    index
                    for index, key in enumerate(
                        sorted(self._schema_parameters, key=lambda key: priority.get(key.casefold(), 4))
                    )
                    if priority.get(key.casefold(), 4) > 3
                ),
                len(option_names),
            )
            option_names.insert(count_index, "generation_count")
            remaining = [element.name for element in self.root_ui_element.children if element.name not in option_names]
            insertion_index = remaining.index("model") + 1
            self.reorder_elements(remaining[:insertion_index] + option_names + remaining[insertion_index:])

    def after_value_set(self, parameter: Parameter, value: Any) -> None:
        super().after_value_set(parameter, value)
        if parameter.name == "generation_count":
            self._generation_count_explicit = True
        if parameter.parent_container_name == "references":
            self._reference_items_used = True
        if parameter.name == "model" and self.get_parameter_by_name("model_schema") is not None:
            self._update_model_schema()
        if parameter.name in {"project_id", "project_board_id"} and not self._refreshing_project_catalog:
            try:
                self._refreshing_project_catalog = True
                self._refresh_project_children(self._get_api_key())
                if parameter.name == "project_id":
                    self._refresh_models(None, None)
            finally:
                self._refreshing_project_catalog = False

    def _add_result_parameters(self) -> None:
        self._output_file = ProjectFileParameter(
            node=self,
            name="output_file",
            default_filename="dreamax_image.png" if self.MEDIA_TYPE == "image" else "dreamax_video.mp4",
        )
        self._output_file.add_parameter()
        for name in ("generation_status", "idempotency_key_used"):
            self.add_parameter(
                ParameterString(name=name, default_value="", allowed_modes={ParameterMode.OUTPUT}, settable=False)
            )
        self.add_parameter(
            Parameter(
                name="media_urls",
                type="list[str]",
                output_type="list[str]",
                default_value=[],
                allowed_modes={ParameterMode.OUTPUT},
                settable=False,
            )
        )
        artifact_type = "ImageUrlArtifact" if self.MEDIA_TYPE == "image" else "VideoUrlArtifact"
        self.add_parameter(
            Parameter(
                name=f"{self.MEDIA_TYPE}s",
                type=f"list[{artifact_type}]",
                output_type=f"list[{artifact_type}]",
                default_value=[],
                allowed_modes={ParameterMode.OUTPUT},
                settable=False,
            )
        )
        self.add_parameter(
            ParameterString(
                name="generation_id", default_value="", allowed_modes={ParameterMode.OUTPUT}, settable=False
            )
        )
        self.add_parameter(
            ParameterDict(
                name="provider_response",
                default_value={},
                tooltip="API adapter가 반환한 비밀정보 제외 응답입니다.",
                allowed_modes={ParameterMode.OUTPUT},
                settable=False,
            )
        )
        for name in ("provider_response", "idempotency_key_used", "media_urls"):
            self.get_parameter_by_name(name).hide = True
        self.add_parameter(
            Parameter(
                name="generation_ids",
                type="list[str]",
                output_type="list[str]",
                default_value=[],
                allowed_modes={ParameterMode.OUTPUT},
                settable=False,
            )
        )
        self.add_parameter(
            ParameterDict(
                name="generation_jobs",
                default_value={},
                allowed_modes={ParameterMode.OUTPUT},
                settable=False,
            )
        )
        for name in ("generation_ids", "generation_jobs"):
            self.get_parameter_by_name(name).hide = True
        self._create_status_parameters(result_details_placeholder=SETUP_MESSAGE)
        self._auto_refresh_catalogs()

    def _add_preview_parameter(self, parameter_type: type[Parameter], tooltip: str) -> None:
        self.add_parameter(
            parameter_type(
                name=self.MEDIA_TYPE,
                display_name="Preview",
                tooltip=tooltip,
                allowed_modes={ParameterMode.OUTPUT, ParameterMode.PROPERTY},
                ui_options={"is_full_width": True, "readonly": True},
                clickable_file_browser=False,
                settable=False,
                pulse_on_run=True,
            )
        )

    def _build_request(self) -> GenerationRequest:
        resume_ids = self._resume_ids()
        timeout = self.get_parameter_value("timeout")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 86400:
            raise ValueError("timeout은 1~86400 사이의 정수(초)여야 합니다.")
        if resume_ids:
            return GenerationRequest(self.MEDIA_TYPE, "", "", resume_job_id=resume_ids[0])
        selected_model = self.get_parameter_value("model")
        model = self._selected_model(selected_model)
        resume = self.get_parameter_value("resume_job_id") or ""
        if not resume and model is None:
            raise DreamAXConfigurationError(SETUP_MESSAGE)
        prompt = self.get_parameter_value("prompt")
        if not isinstance(prompt, str) or len(prompt) > 40000:
            raise ValueError("프롬프트는 40,000자 이하 문자열이어야 합니다.")
        manual_parameters = self.get_parameter_value("model_parameters")
        if not isinstance(manual_parameters, dict):
            raise ValueError("model_parameters는 사전(dict)이어야 합니다.")
        parameters = self._schema_parameter_values(manual_parameters)
        parameters.update(manual_parameters)
        if not resume:
            self.generation_count_value()
            parameters = self.single_output_parameters(model, parameters)
        timeout = self.get_parameter_value("timeout")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 86400:
            raise ValueError("timeout은 1~86400 사이의 정수(초)여야 합니다.")
        references = self._reference_inputs()
        fields = self._request_string_values()
        fields.update(
            {name: resource.id if (resource := self._selected_resource(name)) else "" for name in self._catalogs}
        )
        model_id = model.id if model else selected_model
        return GenerationRequest(self.MEDIA_TYPE, model_id, prompt.strip(), dict(parameters), references, **fields)

    def generation_count_value(self) -> int:
        value = self.get_parameter_value("generation_count")
        if type(value) is not int or not 1 <= value <= 5:
            raise ValueError("generation_count must be an integer from 1 to 5.")
        return value

    @classmethod
    def single_output_parameters(cls, model: Model, parameters: dict[str, Any]) -> dict[str, Any]:
        fields = {cls._field_key(field): field for field in cls._schema_fields(model.input_schema)}
        result = dict(parameters)
        for key in result:
            if key.casefold() in cls.COUNT_PARAMETER_KEYS and key not in fields:
                raise ValueError(f"Unsupported model count parameter: {key}")
        for key, field in fields.items():
            if key and key.casefold() in cls.COUNT_PARAMETER_KEYS:
                minimum = field.get("minimum", field.get("min", 1))
                maximum = field.get("maximum", field.get("max", 1))
                choices = cls._field_choices(field)
                if (
                    (minimum is not None and minimum > 1)
                    or (maximum is not None and maximum < 1)
                    or (choices and 1 not in choices)
                ):
                    raise ValueError("This model does not support a single output per job.")
                result[key] = 1
        return result

    def _resume_ids(self) -> list[str]:
        single = self.get_parameter_value("resume_job_id")
        multiple = self.get_parameter_value("resume_job_ids")
        if not isinstance(single, str) or not isinstance(multiple, list):
            raise ValueError("resume_job_id must be a string; resume_job_ids must be a list.")
        if single.strip() and multiple:
            raise ValueError("Use either resume_job_id or resume_job_ids, not both.")
        ids = [single.strip()] if single.strip() else multiple
        if len(ids) > 5 or any(not isinstance(value, str) or not value.strip() for value in ids):
            raise ValueError("Resume requires up to five non-empty job IDs.")
        ids = [value.strip() for value in ids]
        if len(set(ids)) != len(ids):
            raise ValueError("Resume job IDs must be distinct.")
        return ids

    def _schema_parameter_values(self, manual: dict[str, Any] | None = None) -> dict[str, Any]:
        values = {}
        for key, parameter_name in self._schema_parameters.items():
            value = manual[key] if manual is not None and key in manual else self.get_parameter_value(parameter_name)
            missing = value is None or value == "" or value == [] or value == {}
            if key in self._required_schema_fields and missing:
                raise ValueError(f"필수 모델 파라미터 '{key}' 값을 입력하세요.")
            if not missing:
                values[key] = value
        return values

    def _reference_inputs(self) -> list[Any]:
        parameter = self.get_parameter_by_name("references")
        if self._param_has_incoming_connection("references") or (
            not parameter.get_child_parameters() and not self._reference_items_used
        ):
            # Legacy workflows may still supply a single artifact or a whole
            # list directly. Never resurrect a cache from removed list rows.
            references = self.parameter_values.get("references", [])
        else:
            references = self.get_parameter_list_value("references")
        if references in (None, ""):
            self._validate_reference_inputs([])
            return []
        values = references if isinstance(references, list) else [references]
        if any(not isinstance(value, (dict, BaseArtifact)) for value in values):
            raise ValueError("references에는 이미지/비디오 Artifact, reference_id 또는 media_id 객체를 입력하세요.")
        self._validate_reference_inputs(values)
        return list(values)

    def allow_incoming_connection(
        self, source_node: Any, source_parameter: Parameter, target_parameter: Parameter
    ) -> bool:
        if target_parameter.name == "references" or target_parameter.parent_container_name == "references":
            if self._reference_rules["maximum"] == 0:
                return False
            output_type = source_parameter.output_type or source_parameter.type
            allowed = self.get_parameter_by_name("references")._input_types
            if output_type not in {*allowed, *(f"list[{item}]" for item in allowed), "list"}:
                return False
        return super().allow_incoming_connection(source_node, source_parameter, target_parameter)

    def _validate_reference_inputs(self, values: list[Any]) -> None:
        rules = self._reference_rules
        if rules["maximum"] == 0 and values:
            raise ValueError("이 모델은 레퍼런스 입력을 지원하지 않습니다.")
        if len(values) < rules["minimum"]:
            raise ValueError(f"이 모델은 레퍼런스를 최소 {rules['minimum']}개 연결해야 합니다.")
        if rules["maximum"] is not None and len(values) > rules["maximum"]:
            raise ValueError(f"이 모델은 레퍼런스를 최대 {rules['maximum']}개 연결할 수 있습니다.")
        default_role = self.get_parameter_value("reference_role") or ""
        for value in values:
            if isinstance(value, (ImageArtifact, ImageUrlArtifact)):
                media_type = "image"
            elif isinstance(value, VideoUrlArtifact):
                media_type = "video"
            else:
                media_type = str(value.get("media_type") or value.get("type") or "").casefold()
            if rules["media_types"] and media_type and media_type not in rules["media_types"]:
                raise ValueError(f"이 모델은 {', '.join(rules['media_types'])} 레퍼런스만 지원합니다.")
            role = value.get("role", default_role) if isinstance(value, dict) else default_role
            if rules["roles"] and role and role not in rules["roles"]:
                raise ValueError(f"이 모델은 role '{role}'을 지원하지 않습니다.")

    async def _resolve_references(
        self, references: list[Any], provider: DreamAXProvider, api_key: str, project_id: str
    ) -> list[dict[str, Any]]:
        # Validate the whole list before any reference registration POST.
        for value in references:
            if isinstance(value, dict) and not any(
                isinstance(value.get(key), str) and value[key].strip() for key in ("reference_id", "media_id")
            ):
                raise ValueError("레퍼런스 객체에는 유효한 reference_id 또는 media_id가 필요합니다.")
        resolved = []
        default_role = self.get_parameter_value("reference_role") or ""
        for value in references:
            if isinstance(value, dict) and isinstance(value.get("reference_id"), str) and value["reference_id"].strip():
                resolved.append(
                    {
                        key: item
                        for key, item in value.items()
                        if key in {"reference_id", "role", "position", "source_id"}
                    }
                )
                continue
            media_id = value.get("media_id") if isinstance(value, dict) else value.meta.get("dreamax_media_id")
            role = value.get("role", default_role) if isinstance(value, dict) else default_role
            if isinstance(media_id, str) and media_id:
                reference_id = await provider.reference_from_media(
                    media_id,
                    target_media_type=self.MEDIA_TYPE,
                    project_id=project_id,
                    api_key=api_key,
                )
            elif isinstance(value, BaseArtifact):
                content = await asyncio.to_thread(value.to_bytes)
                media_type, file_name = self._artifact_upload_info(value)
                reference_id = await provider.upload_reference(
                    content,
                    file_name,
                    media_type,
                    target_media_type=self.MEDIA_TYPE,
                    project_id=project_id,
                    api_key=api_key,
                )
            else:
                raise ValueError("레퍼런스 객체에는 reference_id 또는 media_id가 필요합니다.")
            reference = {"reference_id": reference_id}
            if role:
                reference["role"] = role
            resolved.append(reference)
        return resolved

    @staticmethod
    def _artifact_upload_info(artifact: BaseArtifact) -> tuple[str, str]:
        if isinstance(artifact, (ImageArtifact, ImageUrlArtifact)):
            media_type, fallback_extension = "image", ".png"
        elif isinstance(artifact, VideoUrlArtifact):
            media_type, fallback_extension = "video", ".mp4"
        else:
            raise ValueError("DreamAX 레퍼런스는 이미지 또는 비디오 Artifact만 지원합니다.")
        name = str(getattr(artifact, "name", "") or "")
        if isinstance(artifact.value, str):
            url_name = Path(urlsplit(artifact.value).path).name
            name = url_name or name
        if not Path(name).suffix:
            name = f"dreamax-reference{fallback_extension}"
        return media_type, name

    def _request_string_values(self) -> dict[str, str]:
        fields = {}
        for name in self.REQUEST_STRING_FIELDS:
            value = self.get_parameter_value(name)
            if not isinstance(value, str):
                raise ValueError(f"{name}은 문자열이어야 합니다.")
            fields[name] = value.strip()
        if len(fields["idempotency_key"]) > 200:
            raise ValueError("idempotency_key는 200자 이하여야 합니다.")
        return fields

    def _get_api_key(self) -> str:
        key = os.environ.get(self.API_KEY_NAME, "").strip()
        if not key:
            key = (GriptapeNodes.SecretsManager().get_secret(self.API_KEY_NAME) or "").strip()
        if not key:
            raise DreamAXConfigurationError(f"Settings → API Keys & Secrets에 {self.API_KEY_NAME}를 등록하세요.")
        return key

    def _clear_outputs(self, *, keep_job: bool = False) -> None:
        self.set_parameter_value(self.MEDIA_TYPE, None, emit_change=False)
        self.publish_update_to_parameter(self.MEDIA_TYPE, None)
        self.parameter_output_values[f"{self.MEDIA_TYPE}s"] = []
        self.parameter_output_values["media_urls"] = []
        if not keep_job:
            self.parameter_output_values["generation_id"] = ""
            self.parameter_output_values["generation_status"] = ""
            self.parameter_output_values["provider_response"] = {}
            self.parameter_output_values["idempotency_key_used"] = ""
            self.parameter_output_values["generation_ids"] = []
            self.parameter_output_values["generation_jobs"] = {}

    async def _prepare_request(self) -> tuple[GenerationRequest, DreamAXProvider, str]:
        request = self._build_request()
        provider = self._get_provider()
        provider.validate_configuration()
        api_key = self._get_api_key()
        if not request.resume_job_id:
            request = replace(request, idempotency_key=request.idempotency_key or str(uuid4()))
            self.parameter_output_values["idempotency_key_used"] = request.idempotency_key
        return request, provider, api_key

    def _record_failure(self, failure: RuntimeError) -> None:
        self._set_status_results(was_successful=False, result_details=str(failure))
        self._handle_failure_exception(failure)

    def validate_before_node_run(self) -> list[Exception] | None:
        errors = super().validate_before_node_run() or []
        self._clear_outputs(keep_job=True)
        try:
            self._build_request()
            self._get_provider().validate_configuration()
            self._get_api_key()
        except ValueError as error:
            errors.append(error)
        return errors or None

    def _make_artifact(self, url: str, media_id: str = "") -> Any:
        raise NotImplementedError

    def _save_output_file(self, content: bytes, index: int, suffix: str = "") -> str:
        destination = self._output_file.build_file(_index=index + 1)
        if suffix:
            # Clone the native destination to retain all FileOutputSettings policies.
            path = Path(destination.location)
            indexed_path = str(path.with_name(f"{path.stem}_{suffix}{path.suffix}"))
            original_path = destination._file._file_path
            if isinstance(original_path, MacroPath):
                indexed_path = MacroPath(ParsedMacro(indexed_path), dict(original_path.variables))
            destination = copy(destination)
            destination._file = File(
                indexed_path,
                file_metadata=destination._file._file_metadata,
            )
        saved = destination.write_bytes(content)
        response = GriptapeNodes.handle_request(CreateStaticFileDownloadUrlFromPathRequest(file_path=saved.location))
        if not isinstance(response, CreateStaticFileDownloadUrlResultSuccess):
            raise RuntimeError(f"결과 파일은 저장했지만 미리보기 URL을 만들지 못했습니다: {saved.location}")
        return validate_media_url(response.url)

    async def _save_result_media(
        self,
        result: GenerationResult,
        provider: DreamAXProvider,
        api_key: str,
        job_index: int = 0,
        count: int = 1,
        on_saved: Callable[[GenerationResult], None] | None = None,
    ) -> GenerationResult:
        if not result.media_ids:
            return result
        local_urls = []
        for index, media_id in enumerate(result.media_ids):
            if not media_id:
                local_urls.append(result.media_urls[index])
                continue
            if self.MEDIA_TYPE == "image":
                content = await provider.download_image(media_id, api_key=api_key)
            else:
                content, _extension = await provider.download_video(media_id, api_key=api_key)
            if count > 1 or len(result.media_ids) > 1:
                save = asyncio.to_thread(
                    self._save_output_file, content, index, f"job{job_index + 1:02d}_{index + 1:03d}"
                )
            else:
                save = asyncio.to_thread(self._save_output_file, content, index)
            saving = asyncio.create_task(save)
            cancelled = False
            try:
                url = await asyncio.shield(saving)
            except asyncio.CancelledError:
                # A running file writer cannot be cancelled. Drain and retain its result.
                cancelled = True
                url = await saving
            local_urls.append(url)
            if on_saved:
                on_saved(
                    replace(
                        result,
                        media_url=local_urls[0],
                        media_urls=tuple(local_urls),
                        media_ids=result.media_ids[: len(local_urls)],
                        status=result.status if len(local_urls) == len(result.media_ids) else "partial",
                    )
                )
            if cancelled:
                raise asyncio.CancelledError
        return replace(result, media_url=local_urls[0], media_urls=tuple(local_urls))

    async def aprocess(self) -> None:
        self._clear_outputs()
        self._clear_execution_status()
        api_key = ""
        failure: RuntimeError | None = None
        jobs: list[GenerationJob] = []
        try:
            request, provider, api_key = await self._prepare_request()
            resume_ids = self._resume_ids()
            count = len(resume_ids) if resume_ids else self.generation_count_value()
            jobs = [
                GenerationJob(
                    index,
                    "" if resume_ids else job_key(request.idempotency_key, index, count),
                    job_id=resume_ids[index] if resume_ids else "",
                )
                for index in range(count)
            ]
            self._publish_generation_jobs(jobs, api_key)
            validated_model = None
            if not resume_ids:
                validated_model = await provider.validate_request(request, api_key=api_key)
                request = replace(
                    request, parameters=self.single_output_parameters(validated_model, request.parameters)
                )
                request = replace(
                    request,
                    references=await self._resolve_references(
                        request.references, provider, api_key, request.project_id
                    ),
                )
            async with asyncio.timeout(self.get_parameter_value("timeout")):

                async def execute(job: GenerationJob) -> GenerationResult:
                    def updated(value: dict[str, Any]) -> None:
                        job.job_id = value["job_id"]
                        job.status = value["status"]
                        self._publish_generation_jobs(jobs, api_key)

                    job_request = replace(
                        request, idempotency_key=job.idempotency_key, resume_job_id=job.job_id if resume_ids else ""
                    )
                    result = await provider.generate(
                        job_request, api_key=api_key, on_update=updated, validated_model=validated_model
                    )
                    job.job_id = result.request_id or job.job_id

                    def saved(value: GenerationResult) -> None:
                        job.result = value
                        job.status = value.status
                        self._publish_generation_jobs(jobs, api_key)

                    result = await self._save_result_media(result, provider, api_key, job.index, count, saved)
                    for url in result.media_urls or (result.media_url,):
                        validate_media_url(url)
                    return result

                await run_jobs(jobs, execute, lambda: self._publish_generation_jobs(jobs, api_key))
            if any(job.result for job in jobs):
                self._finish_generation_jobs(jobs, api_key)
            else:
                self.parameter_output_values["generation_status"] = "failed"
                failure = RuntimeError(
                    str(redact("; ".join(job.error for job in jobs), api_key)) or "DreamAX generation failed."
                )
        except asyncio.CancelledError:
            self._publish_generation_jobs(jobs, api_key)
            self._set_status_results(was_successful=False, result_details="DreamAX 생성 대기가 취소되었습니다.")
            raise
        except TimeoutError:
            for job in jobs:
                if job.result is None and job.status == "cancelled":
                    job.status = "timed_out"
            self._publish_generation_jobs(jobs, api_key)
            if any(job.result for job in jobs):
                self._finish_generation_jobs(jobs, api_key)
            else:
                self.parameter_output_values["generation_status"] = "timed_out"
                failure = RuntimeError(
                    "DreamAX 대기 시간이 초과되었습니다. generation_ids를 resume_job_ids에 넣어 조회하세요."
                )
        except Exception as error:
            message = str(error)
            if api_key:
                message = message.replace(api_key, "[REDACTED]")
            failure = RuntimeError(message or "DreamAX 생성 중 오류가 발생했습니다.")
        if failure is not None:
            # Outside the except block so a provider traceback cannot expose credentials.
            self._record_failure(failure)

    def _publish_generation_jobs(self, jobs: list[GenerationJob], api_key: str) -> None:
        if not jobs:
            return
        self.parameter_output_values["generation_ids"] = [job.job_id for job in jobs if job.job_id]
        self.parameter_output_values["generation_id"] = next((job.job_id for job in jobs if job.job_id), "")
        self.parameter_output_values["generation_jobs"] = redact(
            {
                "jobs": [
                    {
                        "index": job.index,
                        "job_id": job.job_id,
                        "status": job.status,
                        "idempotency_key": job.idempotency_key,
                        "error": job.error,
                        "media_ids": list(job.result.media_ids) if job.result else [],
                        "media_urls": list(job.result.media_urls or (job.result.media_url,)) if job.result else [],
                    }
                    for job in jobs
                ]
            },
            api_key,
        )
        results = [job.result for job in jobs if job.result]
        urls = [url for result in results for url in result.media_urls or (result.media_url,)]
        artifacts = [
            self._make_artifact(url, result.media_ids[index] if index < len(result.media_ids) else "")
            for result in results
            for index, url in enumerate(result.media_urls or (result.media_url,))
        ]
        if artifacts:
            self.set_parameter_value(self.MEDIA_TYPE, artifacts[0], emit_change=False)
            self.publish_update_to_parameter(self.MEDIA_TYPE, artifacts[0])
        self.parameter_output_values[f"{self.MEDIA_TYPE}s"] = artifacts
        self.parameter_output_values["media_urls"] = urls
        provider_response = {}
        if len(jobs) > 1:
            provider_response = {"jobs": [result.provider_response for result in results]}
        elif results:
            provider_response = results[0].provider_response
        self.parameter_output_values["provider_response"] = redact(provider_response, api_key)

    def _finish_generation_jobs(self, jobs: list[GenerationJob], api_key: str) -> None:
        self._publish_generation_jobs(jobs, api_key)
        successful = sum(job.result is not None for job in jobs)
        complete = successful == len(jobs) and all(job.status == "completed" for job in jobs)
        self.parameter_output_values["generation_status"] = "completed" if complete else "partial"
        self._set_status_results(
            was_successful=True,
            result_details=(
                "DreamAX 생성이 완료되었습니다."
                if complete
                else f"일부 생성만 성공했습니다 ({successful}/{len(jobs)}). generation_jobs에서 복구 정보를 확인하세요."
            ),
        )
