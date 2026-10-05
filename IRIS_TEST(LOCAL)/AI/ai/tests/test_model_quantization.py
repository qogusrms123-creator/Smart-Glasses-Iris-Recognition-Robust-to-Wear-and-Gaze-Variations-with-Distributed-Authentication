import numpy as np
import pytest
import torch

from iris_ai.deployment.int8 import Int8Adapter, calibrate_output, squared_l2_int8
from iris_ai.models import IrisEmbedding
from iris_ai.training.loss import mine_triplets, metric_loss


def test_mobilenet_shape_normalization_and_real_backward():
    torch.set_num_threads(2)
    torch.manual_seed(42)
    model = IrisEmbedding()
    images = torch.randn(4, 1, 160, 160)
    z = model(images)
    assert z.shape == (4, 128) and torch.isfinite(z).all()
    torch.testing.assert_close(z.norm(dim=1), torch.ones(4))
    loss, stats = metric_loss(z, torch.tensor([0, 0, 1, 1]), torch.arange(4), margin=2.)
    loss.backward()
    assert stats["triplets"] == 4
    assert model.head.weight.grad is not None
    assert torch.isfinite(model.head.weight.grad).all() and model.head.weight.grad.abs().sum() > 0


def test_cross_condition_mining_uses_conditions_not_only_batch():
    rows = [{"gaze": gaze, "wear_pose": "normal"} for gaze in ["front", "front", "left", "front", "left"]]
    ids = torch.tensor([0, 1, 2, 3, 4])
    labels = torch.tensor([0, 0, 0, 1, 1])
    z = torch.nn.functional.normalize(torch.randn(5, 128), dim=1)
    triplets, stats = mine_triplets(z, labels, ids, rows, True)
    assert stats["fallback_anchors"] == 0
    for a, p, n in triplets.tolist():
        assert rows[a]["gaze"] != rows[p]["gaze"]
        assert labels[a] == labels[p] and labels[a] != labels[n]


def test_int8_rounding_saturation_and_accumulation():
    adapter = Int8Adapter(1/128)
    values = np.zeros((1, 128))
    values[0, :6] = np.array([-.5, .5, -1.5, 1.5, -200, 200]) / 128
    q, stats = adapter.encode_with_stats(values)
    assert q.dtype == np.int8 and q.nbytes == 128
    assert q[0, :6].tolist() == [0, 1, -1, 2, -128, 127]
    assert stats["saturation_fraction"] == 2/128
    assert squared_l2_int8(np.full(128, -128, np.int8), np.full(128, 127, np.int8)) == 128*255**2
    with pytest.raises(ValueError):
        Int8Adapter(1/127)


def test_calibration_is_fixed_power_of_two():
    z = np.ones((8, 128)) / np.sqrt(128)
    adapter = calibrate_output(z)
    assert np.log2(adapter.scale).is_integer()
    assert adapter.encode(z).shape == (8, 128)
    assert adapter.metadata()["full_network_quantized"] is False
