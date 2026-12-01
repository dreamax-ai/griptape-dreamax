from typing import Any

from griptape.artifacts import ImageUrlArtifact
from griptape_nodes.exe_types.param_types.parameter_image import ParameterImage

from griptape_nodes_library_dreamax.dreamax_generation_node import DreamAXGenerationNode


class DreamAXImageGeneration(DreamAXGenerationNode):
    """One image node with a selector for all documented DreamAX image models."""

    MEDIA_TYPE = "image"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.description = "DreamAX 모델을 선택해 이미지를 생성합니다."
        self._add_preview_parameter(ParameterImage, "생성된 이미지")
        self._add_result_parameters()

    def _make_artifact(self, url: str, media_id: str = "") -> ImageUrlArtifact:
        return ImageUrlArtifact(value=url, meta={"dreamax_media_id": media_id} if media_id else {})
