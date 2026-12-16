"""Same encoder wrapper with model revision recorded and forward-locked."""

import json
from pathlib import Path


def get_model_revision(lock_path):
    path = Path(lock_path)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))["model_revision"]
    from huggingface_hub import HfApi
    info = HfApi().model_info("BAAI/bge-m3")
    assert info.sha
    record = {"model_name": "BAAI/bge-m3", "model_revision": info.sha,
              "historical_model_revision": "UNKNOWN_NOT_PINNED",
              "classification": "FORWARD_RUNTIME_PIN_NOT_HISTORICAL_FACT",
              "chosen_before_heldout_inference": True}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return info.sha


def load_bge_model(lock_path, atomic=False):
    import torch
    from sentence_transformers import SentenceTransformer
    from sentence_transformers.models import Transformer
    from .memory_loading import tokenizer_before_weights
    revision = get_model_revision(lock_path)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    with tokenizer_before_weights(Transformer) as allocation:
        model_arguments = {"low_cpu_mem_usage": True}
        if device == "cuda":
            model_arguments["device_map"] = {"": "cuda"}
        model = SentenceTransformer("BAAI/bge-m3", device=device, revision=revision,
                                    model_kwargs=model_arguments)
    allocation["direct_single_device_weight_placement"] = device
    model.finagent_allocation_metadata = allocation
    if atomic:
        model.max_seq_length = 1024
    else:
        assert model.max_seq_length == 8192, "Frozen raw model capability drift"
    assert model.get_sentence_embedding_dimension() == 1024
    assert {str(parameter.dtype) for parameter in model.parameters()} == {"torch.float32"}, "No reduced precision allowed"
    assert not any(parameter.is_meta for parameter in model.parameters()), "Unmaterialized parameters are not a model"
    assert all(parameter.device.type == device for parameter in model.parameters()), "Unexpected offload/mixed placement"
    return model
