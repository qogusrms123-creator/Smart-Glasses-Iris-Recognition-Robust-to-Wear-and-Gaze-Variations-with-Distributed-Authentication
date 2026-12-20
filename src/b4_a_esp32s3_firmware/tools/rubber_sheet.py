"""Centered circle-to-ellipse rubber sheet, 512 angular x 64 radial samples.
Mask is a conservative intensity/bounds heuristic, not an eyelid segmentation.
"""
import numpy as np
from PIL import Image

def unwrap(image, detection, width=512, height=64):
    if not detection.get('detected'):
        raise ValueError('홍채 경계를 검출하지 못했습니다. 눈을 뜨고 다시 촬영하세요.')
    d=detection
    if min(width,height)<2 or min(d['rx'],d['ry'])<=d['pupil_radius']:
        raise ValueError('동공과 홍채 경계가 올바르지 않습니다.')
    gray=np.asarray(image.convert('L'),dtype=np.float32)
    theta=(np.arange(width)+.5)*2*np.pi/width
    a=theta-d['angle']
    outer=1/np.sqrt((np.cos(a)/d['rx'])**2+(np.sin(a)/d['ry'])**2)
    radial=(np.arange(height)+.5)/height
    radius=d['pupil_radius']+radial[:,None]*(outer-d['pupil_radius'])
    x=d['cx']+radius*np.cos(theta)
    y=d['cy']+radius*np.sin(theta)
    valid=(x>=0)&(y>=0)&(x<gray.shape[1]-1)&(y<gray.shape[0]-1)
    x=np.clip(x,0,gray.shape[1]-1.001);y=np.clip(y,0,gray.shape[0]-1.001)
    ix=x.astype(int);iy=y.astype(int);fx=x-ix;fy=y-iy
    pixels=(gray[iy,ix]*(1-fx)*(1-fy)+gray[iy,ix+1]*fx*(1-fy)
            +gray[iy+1,ix]*(1-fx)*fy+gray[iy+1,ix+1]*fx*fy)
    # Inspect all interpolation neighbors to conservatively exclude glints/dark occlusion.
    for dx,dy in [(0,0),(1,0),(0,1),(1,1)]:
        value=gray[iy+dy,ix+dx]
        valid&=(value>15)&(value<245)
    raw=Image.fromarray(np.rint(pixels).astype('uint8'))
    mask=Image.fromarray(valid.astype('uint8')*255)
    return raw,mask
