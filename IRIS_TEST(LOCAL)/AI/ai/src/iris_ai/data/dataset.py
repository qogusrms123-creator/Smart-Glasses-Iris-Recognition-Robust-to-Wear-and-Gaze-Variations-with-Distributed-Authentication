from pathlib import Path

import torch
from PIL import Image
from torch.utils.data import Dataset
from torchvision import transforms as T
from torchvision.transforms import InterpolationMode


def build_transform(size=160, augment=False):
    operations = [T.Grayscale(num_output_channels=1),
                  T.Resize((size, size), interpolation=InterpolationMode.BILINEAR, antialias=True)]
    if augment:
        operations += [
            T.RandomAffine(degrees=10, translate=(.1, .1), scale=(.9, 1.1),
                           interpolation=InterpolationMode.BILINEAR, fill=128),
            T.RandomPerspective(distortion_scale=.1, p=.2, interpolation=InterpolationMode.BILINEAR, fill=128),
            T.ColorJitter(brightness=.15, contrast=.15),
            T.RandomApply([T.GaussianBlur(3, sigma=(.1, 1.0))], p=.15),
        ]
    operations += [T.ToTensor()]
    if augment:
        operations += [T.RandomErasing(p=.2, scale=(.01, .08), ratio=(.5, 2.), value=.5)]
    operations += [T.Normalize(mean=[.5], std=[.5])]
    return T.Compose(operations)


class IrisDataset(Dataset):
    def __init__(self, rows, data_root, size=160, augment=False):
        self.rows = list(rows)
        self.root = Path(data_root).resolve()
        self.transform = build_transform(size, augment)
        self.label_mapping = {eye: i for i, eye in enumerate(sorted({r["eye_id"] for r in rows}))}
        self.paths = []
        for row in rows:
            relative = Path(row["image_path"])
            path = (self.root / relative).resolve()
            if relative.is_absolute() or not path.is_relative_to(self.root):
                raise ValueError("Image path must stay within data_root")
            if not path.is_file():
                raise FileNotFoundError(path)
            self.paths.append(path)

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        try:
            with Image.open(self.paths[index]) as image:
                tensor = self.transform(image)
        except (OSError, ValueError) as error:
            raise RuntimeError(f"Cannot decode image: {self.rows[index]['image_path']}") from error
        if not torch.isfinite(tensor).all():
            raise ValueError("Non-finite input")
        return tensor, self.label_mapping[self.rows[index]["eye_id"]], index

