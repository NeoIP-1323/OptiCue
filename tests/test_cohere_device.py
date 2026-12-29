"""Exercise speech-device selection without requiring PyTorch in the API environment."""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from speech_server import cohere_server as server


@pytest.fixture
def runtime(monkeypatch):
    torch = MagicMock(float32="torch.float32", float16="torch.float16", bfloat16="torch.bfloat16")
    torch.device.side_effect = lambda name: SimpleNamespace(type=name.split(":")[0], name=name)
    transforms = MagicMock()
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", transforms)
    monkeypatch.setattr(server, "_processor", None)
    monkeypatch.setattr(server, "_model", None)
    monkeypatch.setattr(server, "DEVICE", "auto")
    return torch, transforms


def test_cold_health_needs_no_model_dependencies(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", None)
    monkeypatch.setitem(sys.modules, "transformers", None)
    monkeypatch.setattr(server, "_model", None)
    monkeypatch.setattr(server, "DEVICE", "auto")
    info = server.health()
    assert not info["loaded"]
    assert (info["device"], info["dtype"]) == ("auto", "auto")
    monkeypatch.setattr(server, "DEVICE", "cpu")
    assert server.health()["dtype"] == "float32"


@pytest.mark.parametrize("configured,available,expected", [
    ("auto", False, "cpu"),
    ("cpu", True, "cpu"),
])
def test_cpu_uses_float32_and_reuses_model(runtime, monkeypatch, configured, available, expected):
    torch, transforms = runtime
    monkeypatch.setattr(server, "DEVICE", configured)
    torch.cuda.is_available.return_value = available
    load = transforms.AutoModelForSpeechSeq2Seq.from_pretrained
    model = load.return_value.to.return_value
    model.device.type = expected
    model.device.__str__.return_value = expected
    model.dtype = torch.float32
    assert server._load()[1] is server._load()[1] is model
    load.assert_called_once_with(server.MODEL, dtype=torch.float32)
    assert load.return_value.to.call_args.args[0].type == expected
    model.eval.assert_called_once()
    info = server.health()
    assert info["loaded"] and (info["device"], info["dtype"]) == (expected, "float32")
    server.release()
    assert not server.health()["loaded"]
    torch.cuda.device.assert_not_called()
    torch.cuda.empty_cache.assert_not_called()


@pytest.mark.parametrize("configured,native,expected", [
    ("auto", True, "torch.bfloat16"),
    ("cuda:1", False, "torch.float16"),
])
def test_precision_follows_selected_gpu(runtime, monkeypatch, configured, native, expected):
    torch, _ = runtime
    monkeypatch.setattr(server, "DEVICE", configured)
    torch.cuda.is_available.return_value = True
    torch.cuda.is_bf16_supported.return_value = native
    device, dtype = server._inference_target(torch)
    assert device.name == ("cuda" if configured == "auto" else configured)
    torch.cuda.device.assert_called_once_with(device)
    torch.cuda.is_bf16_supported.assert_called_once_with(including_emulation=False)
    assert dtype == expected


def test_unavailable_explicit_cuda_explains_how_to_recover(runtime, monkeypatch):
    torch, transforms = runtime
    monkeypatch.setattr(server, "DEVICE", "cuda")
    torch.cuda.is_available.return_value = False
    with pytest.raises(RuntimeError, match="COHERE_SPEECH_DEVICE"):
        server._load()
    transforms.AutoProcessor.from_pretrained.assert_not_called()
    assert not server.health()["loaded"]


def test_auto_falls_back_if_driver_cannot_query_the_gpu(runtime):
    torch, _ = runtime
    torch.cuda.is_available.return_value = True
    torch.cuda.is_bf16_supported.side_effect = AssertionError("Invalid device id")
    device, dtype = server._inference_target(torch)
    assert (device.type, dtype) == ("cpu", torch.float32)


def test_failed_first_load_retains_no_partial_state(runtime):
    torch, transforms = runtime
    torch.cuda.is_available.return_value = False
    transforms.AutoModelForSpeechSeq2Seq.from_pretrained.side_effect = OSError("download interrupted")
    with pytest.raises(OSError, match="interrupted"):
        server._load()
    assert server._processor is server._model is None
