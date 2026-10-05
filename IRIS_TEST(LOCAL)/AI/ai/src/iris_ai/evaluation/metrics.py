import numpy as np


def _scores(genuine, impostor):
    genuine, impostor = np.asarray(genuine, dtype=np.float64), np.asarray(impostor, dtype=np.float64)
    if not genuine.size or not impostor.size:
        raise ValueError("Verification requires genuine and impostor comparisons")
    if not np.isfinite(genuine).all() or not np.isfinite(impostor).all():
        raise ValueError("Non-finite verification score")
    return genuine, impostor


def roc_points(genuine, impostor):
    genuine, impostor = _scores(genuine, impostor)
    scores = np.concatenate([genuine, impostor])
    labels = np.concatenate([np.ones(len(genuine), dtype=np.int64), np.zeros(len(impostor), dtype=np.int64)])
    order = np.argsort(-scores, kind="stable")
    scores, labels = scores[order], labels[order]
    ends = np.r_[np.where(np.diff(scores) != 0)[0], len(scores) - 1]
    true_accepts = np.cumsum(labels)[ends]
    false_accepts = ends + 1 - true_accepts
    # Include rejecting every pair and keep tied scores inseparable under score >= threshold.
    thresholds = np.r_[np.nextafter(scores[0], np.inf), scores[ends]]
    tar = np.r_[0., true_accepts / len(genuine)]
    far = np.r_[0., false_accepts / len(impostor)]
    return thresholds, far, tar


def eer(genuine, impostor):
    _, far, tar = roc_points(genuine, impostor)
    delta = far + tar - 1
    right = int(np.searchsorted(delta, 0))
    if right == 0:
        return float(far[0])
    left = right - 1
    weight = -delta[left] / (delta[right] - delta[left])
    return float(far[left] + weight * (far[right] - far[left]))


def fit_thresholds(genuine, impostor, target_fars=(.01, .001)):
    thresholds, far, tar = roc_points(genuine, impostor)
    result = {}
    for target in target_fars:
        eligible = np.flatnonzero(far <= target)
        index = int(eligible[-1])
        result[str(target)] = {"threshold": float(thresholds[index]), "validation_far": float(far[index]),
                               "validation_tar": float(tar[index])}
    return result


def summarize(genuine, impostor, operating_points):
    genuine, impostor = _scores(genuine, impostor)
    rates = {}
    for target, point in operating_points.items():
        threshold = point["threshold"]
        tar = float(np.mean(genuine >= threshold))
        rates[target] = {"threshold": threshold, "far": float(np.mean(impostor >= threshold)),
                         "tar": tar, "frr": 1 - tar}
    return {"eer": eer(genuine, impostor), "genuine_pairs": len(genuine), "impostor_pairs": len(impostor),
            "at_validation_thresholds": rates, "accept_rule": "score >= threshold"}

