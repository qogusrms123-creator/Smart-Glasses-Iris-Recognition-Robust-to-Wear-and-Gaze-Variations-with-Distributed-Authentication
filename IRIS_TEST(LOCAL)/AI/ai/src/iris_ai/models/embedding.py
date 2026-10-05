import torch
from torch import nn
from torch.nn import functional as F
from torchvision.models import MobileNet_V3_Small_Weights, mobilenet_v3_small


class IrisEmbedding(nn.Module):
    def __init__(self, embedding_dim=128, pretrained=False, l2_eps=1e-12, input_size=160):
        super().__init__()
        if embedding_dim != 128:
            raise ValueError("Embedding dimension is fixed at 128")
        weights = MobileNet_V3_Small_Weights.IMAGENET1K_V1 if pretrained else None
        backbone = mobilenet_v3_small(weights=weights)
        rgb = backbone.features[0][0]
        gray = nn.Conv2d(1, rgb.out_channels, rgb.kernel_size, rgb.stride,
                         rgb.padding, bias=False)
        with torch.no_grad():
            # Sum reproduces the convolution of an identically normalized grayscale
            # image repeated across RGB. It does not reproduce RGB ImageNet preprocessing.
            gray.weight.copy_(rgb.weight.sum(dim=1, keepdim=True))
        backbone.features[0][0] = gray
        self.features = backbone.features
        self.pool = nn.AdaptiveAvgPool2d(1)
        channels = backbone.classifier[0].in_features
        self.head = nn.Linear(channels, embedding_dim)
        self.l2_eps = l2_eps

    def forward(self, images):
        features = self.pool(self.features(images)).flatten(1)
        embedding = self.head(features).float()
        return F.normalize(embedding, p=2, dim=1, eps=self.l2_eps)

