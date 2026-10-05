import torch
from torch.nn import functional as F

from ..data.manifest import different_condition


def mine_triplets(embeddings, labels, image_indices, rows=None, cross_conditions=False, margin=.2):
    distances = torch.cdist(embeddings.detach().float(), embeddings.detach().float())
    labels = labels.to(distances.device)
    ids = image_indices.to(distances.device)
    triplets, fallback, anchors = [], 0, 0
    for a in range(len(labels)):
        positives = torch.where((labels == labels[a]) & (ids != ids[a]))[0]
        negatives = torch.where(labels != labels[a])[0]
        if not len(positives) or not len(negatives):
            continue
        anchors += 1
        if cross_conditions:
            candidates = [int(p) for p in positives if different_condition(rows[int(ids[a])], rows[int(ids[p])])]
            if candidates:
                positives = torch.tensor(candidates, device=labels.device)
            else:
                fallback += 1
        for p in positives:
            dap = distances[a, p]
            semi_hard = negatives[(distances[a, negatives] > dap) & (distances[a, negatives] < dap + margin)]
            candidates = semi_hard if len(semi_hard) else negatives
            n = candidates[torch.randint(len(candidates), (), device=labels.device)]
            triplets.append((a, int(p), int(n)))
    indices = torch.tensor(triplets, dtype=torch.long, device=embeddings.device).reshape(-1, 3)
    return indices, {"triplets": len(indices), "anchors": anchors, "fallback_anchors": fallback}


def metric_loss(embeddings, labels, image_indices, rows=None, cross_conditions=False, margin=.2):
    indices, stats = mine_triplets(embeddings, labels, image_indices, rows, cross_conditions, margin)
    if not len(indices):
        return embeddings.sum() * 0, stats
    a, p, n = indices.unbind(dim=1)
    loss = F.triplet_margin_loss(embeddings[a].float(), embeddings[p].float(), embeddings[n].float(),
                                 margin=margin, p=2, reduction="mean")
    return loss, stats

