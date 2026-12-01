from typing import Any

from griptape.artifacts import VideoUrlArtifact
from griptape_nodes.exe_types.param_types.parameter_video import ParameterVideo

from griptape_nodes_library_dreamax.dreamax_generation_node import DreamAXGenerationNode


class DreamAXVideoGeneration(DreamAXGenerationNode):
    """One video node with a selector for all documented DreamAX video models."""

    MEDIA_TYPE = "video"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.description = "DreamAX 모델을 선택해 비디오를 생성합니다."
        self._add_preview_parameter(ParameterVideo, "생성된 비디오")
        self._add_result_parameters()

    def _make_artifact(self, url: str, media_id: str = "") -> VideoUrlArtifact:
        return VideoUrlArtifact(value=url, meta={"dreamax_media_id": media_id} if media_id else {})
