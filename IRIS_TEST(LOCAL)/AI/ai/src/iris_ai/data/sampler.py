import math
import random
from collections import defaultdict

from torch.utils.data import Sampler

from .manifest import different_condition


class EyeBatchSampler(Sampler):
    def __init__(self, rows, eyes_per_batch=16, images_per_eye=4, seed=42,
                 cross_conditions=False, max_steps=0):
        self.rows = rows
        self.groups = defaultdict(list)
        for index, row in enumerate(rows):
            self.groups[row["eye_id"]].append(index)
        if len(self.groups) < 2 or any(len(g) < 2 for g in self.groups.values()):
            raise ValueError("Triplet batches require at least two eyes with two distinct images each")
        self.eyes = sorted(self.groups)
        self.p = min(eyes_per_batch, len(self.eyes))
        self.k = images_per_eye
        self.seed, self.epoch = seed, 0
        self.cross_conditions = cross_conditions
        if cross_conditions and not any(
                different_condition(rows[a], rows[b]) for g in self.groups.values() for a in g for b in g):
            raise ValueError("B2/B3 require real gaze/wear_pose labels. Current manifest has no cross-condition positives.")
        self.steps = math.ceil(len(rows) / (self.p * self.k))
        if max_steps:
            self.steps = min(self.steps, max_steps)

    def set_epoch(self, epoch):
        self.epoch = epoch

    def __len__(self):
        return self.steps

    def __iter__(self):
        rng = random.Random(self.seed + self.epoch)
        for _ in range(self.steps):
            batch = []
            for eye in rng.sample(self.eyes, self.p):
                group = list(self.groups[eye])
                rng.shuffle(group)
                if self.cross_conditions:
                    anchor, remaining = group[0], group[1:]
                    remaining.sort(key=lambda j: not different_condition(self.rows[anchor], self.rows[j]))
                    group = [anchor, *remaining]
                selected = group[:self.k]
                # Repeated samples can fill a short class, but the loss excludes identical image indices.
                if len(selected) < self.k:
                    selected += rng.choices(group, k=self.k - len(selected))
                batch.extend(selected)
            yield batch

