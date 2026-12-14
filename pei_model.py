# pei_model.py
from pathlib import Path
from typing import Iterable

import cv2
import torch
import torchvision


# Интервалы (начало, конец) в миллисекундах
Segment = tuple[int, int]

# Путь к весам — положи .pt рядом с этим файлом
MODEL_PATH = Path(__file__).with_name("model.pt")

# Порядок классов должен совпадать с model_classes.json, сохранённым при обучении
CLASSES = ["SOLDERING", "OTHER_ACTIVITY", "IDLE", "UNCERTAIN"]
NUM_CLASSES = len(CLASSES)
SOLDERING_INDEX = CLASSES.index("SOLDERING")

# Нормализация ImageNet — та же, что в train.py
_MEAN = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
_STD = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)

_model = None
_device = None


def _pick_device() -> torch.device:
    if torch.cuda.is_available():
        return torch.device("cuda")
    if torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


def _build_model() -> torch.nn.Module:
    model = torchvision.models.resnet18(weights=None)
    model.fc = torch.nn.Linear(model.fc.in_features, NUM_CLASSES)
    return model


def _load_model():
    global _model, _device
    if _model is None:
        _device = _pick_device()

        _model = _build_model()

        state_dict = torch.load(MODEL_PATH, map_location="cpu")

        # На случай, если веса сохранены под ключом "model_state_dict" / "state_dict"
        if isinstance(state_dict, dict) and "model_state_dict" in state_dict:
            state_dict = state_dict["model_state_dict"]
        elif isinstance(state_dict, dict) and "state_dict" in state_dict:
            state_dict = state_dict["state_dict"]

        _model.load_state_dict(state_dict)
        _model = _model.to(_device)
        _model.eval()

    return _model, _device


def _preprocess(frame) -> torch.Tensor:
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    rgb = cv2.resize(rgb, (224, 224))
    tensor = torch.from_numpy(rgb).permute(2, 0, 1).float() / 255.0
    tensor = (tensor.unsqueeze(0) - _MEAN) / _STD
    return tensor


def _is_positive(model, device, tensor: torch.Tensor) -> bool:
    try:
        with torch.no_grad():
            output = model(tensor.to(device))
    except RuntimeError:
        if device.type == "mps":
            device = torch.device("cpu")
            model = model.to(device)
            with torch.no_grad():
                output = model(tensor.to(device))
        else:
            raise

    if output.numel() == 1:
        return torch.sigmoid(output).item() > 0.5
    return output.argmax(dim=1).item() == SOLDERING_INDEX


def analyze_video(
    path: Path,
    progress: callable,
    cancelled: callable,
) -> Iterable[Segment]:
    model, device = _load_model()

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise RuntimeError(f"Не удалось открыть видео: {path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    frame_ms = 1000.0 / fps

    segments: list[Segment] = []
    current_start: int | None = None
    frame_idx = 0

    try:
        while True:
            if cancelled():
                break

            ret, frame = cap.read()
            if not ret:
                break

            tensor = _preprocess(frame)
            positive = _is_positive(model, device, tensor)
            timestamp_ms = int(frame_idx * frame_ms)

            if positive and current_start is None:
                current_start = timestamp_ms
            elif not positive and current_start is not None:
                segments.append((current_start, timestamp_ms))
                current_start = None

            frame_idx += 1
            if total_frames > 0:
                progress(int(frame_idx * 100 / total_frames))

        if current_start is not None:
            segments.append((current_start, int(frame_idx * frame_ms)))

    finally:
        cap.release()

    return segments