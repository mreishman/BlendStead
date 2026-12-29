import pytest
from pydantic import ValidationError

from blendstead_core.schemas import RenderSettings


def test_device_resolution():
    backends = ["OPTIX", "CUDA"]
    assert RenderSettings().resolve_cycles_device(backends) == "OPTIX"
    assert RenderSettings().resolve_cycles_device([]) == "CPU"
    assert RenderSettings(cycles_device="CPU").resolve_cycles_device(backends) == "CPU"
    assert RenderSettings(cycles_device="GPU").resolve_cycles_device([]) is None
    assert RenderSettings(cycles_device="HIP").resolve_cycles_device(backends) is None
    settings = RenderSettings(cycles_device="cuda, optix, CUDA")
    assert settings.cycles_device == "CUDA,OPTIX"
    assert settings.resolve_cycles_device(backends) == "CUDA"


@pytest.mark.parametrize("policy", ["", "GPU,CPU", "OPTIX,", "unknown", "AUTO,CUDA"])
def test_invalid_device(policy):
    with pytest.raises(ValidationError):
        RenderSettings(cycles_device=policy)
