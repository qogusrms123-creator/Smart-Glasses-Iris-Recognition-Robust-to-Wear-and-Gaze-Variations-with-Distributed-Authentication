"""Convert an FP32 ONNX embedding model into the board's FP32 engine format.

    python tools/fp32_model_export.py [--variant A|C] [ONNX]

Writes (all generated, do not edit by hand), for B4 A / B4 C:
  models/iris_fp32_weights.bin            models/b4_c/iris_fp32_weights.bin       FP32 weights in flash
  firmware_live/main/fp32_model_program_a.h  .../fp32_model_program_c.h          layers and arena plan
  models/interface_fp32.json              models/b4_c/interface_fp32.json         model contract
  test_data_b4_fp32/*.bin                 test_data_b4_c_fp32/*.bin               self-test reference
The firmware picks one with the CMake option IRIS_MODEL (C by default; fp32_model_program.h selects).

Supported layers (MobileNetV3-style): Conv (general, depthwise, 1x1), Gemm, Relu,
HardSwish, HardSigmoid, GlobalAveragePool, ReduceMean (height), Mul (channel scale), Add, Flatten, Cast and
the final L2 normalisation (ReduceL2/Clip/Expand/Div). BatchNorm must already be folded.
Input must be 1x1x64x512 (normalised gray), output 1x128 FP32.
"""
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
VARIANTS = {
    'A': dict(model=ROOT / 'models/iris_fp32_A.onnx', weights=ROOT / 'models/iris_fp32_weights.bin',
              interface=ROOT / 'models/interface_fp32.json', fixtures=ROOT / 'test_data_b4_fp32'),
    'C': dict(model=ROOT / 'models/b4_c/iris_fp32_C.onnx', weights=ROOT / 'models/b4_c/iris_fp32_weights.bin',
              interface=ROOT / 'models/b4_c/interface_fp32.json', fixtures=ROOT / 'test_data_b4_c_fp32'),
    # C(2): same architecture as C, weights trained further (tools/export_b4_onnx.py C2)
    'C2': dict(model=ROOT / 'models/b4_c2/iris_fp32_C2.onnx', weights=ROOT / 'models/b4_c2/iris_fp32_weights.bin',
               interface=ROOT / 'models/b4_c2/interface_fp32.json', fixtures=ROOT / 'test_data_b4_c2_fp32'),
}
VARIANT = 'A'
MODEL = WEIGHTS = PROGRAM = INTERFACE = FIXTURES = PIPELINE = None


def select(variant):
    global VARIANT, MODEL, WEIGHTS, PROGRAM, INTERFACE, FIXTURES, PIPELINE
    v = VARIANTS[variant]
    VARIANT, MODEL, WEIGHTS, INTERFACE, FIXTURES = variant, v['model'], v['weights'], v['interface'], v['fixtures']
    PROGRAM = ROOT / f'firmware_live/main/fp32_model_program_{variant.lower()}.h'
    PIPELINE = f'esp32s3_fp32_b4_{variant.lower()}_512x64'
INPUT_SHAPE = [1, 1, 64, 512]
OP = {'CONV': 0, 'DWCONV': 1, 'PWCONV': 2, 'GAP': 3, 'MULCH': 4, 'ADD': 5, 'L2NORM': 6, 'MEAN_HEIGHT': 7}
ACT = {'Relu': 1, 'HardSwish': 2, 'HardSigmoid': 3}
FIELDS = ['type', 'act', 'in0', 'in1', 'out', 'w', 'b', 'cin', 'cout', 'ih', 'iw', 'oh', 'ow', 'k', 'stride_h', 'stride_w', 'pad']


def block4(w):
    """1x1 / fully connected weights [cout, cin(,1,1)] -> [ceil(cout/4), cin, 4], zero-padded.
    The engine reads the 4 output channels of one input channel from adjacent floats."""
    w = w.reshape(w.shape[0], -1)
    cout, cin = w.shape
    blocks = (cout + 3) // 4
    padded = np.zeros((blocks * 4, cin), np.float32)
    padded[:cout] = w
    return padded.reshape(blocks, 4, cin).transpose(0, 2, 1).copy()


def convert(src):
    import onnx
    from onnx import numpy_helper, shape_inference
    m = shape_inference.infer_shapes(onnx.load(str(src)))
    g = m.graph
    shapes = {v.name: [d.dim_value for d in v.type.tensor_type.shape.dim]
              for v in list(g.value_info) + list(g.output) + list(g.input)}
    init = {t.name: numpy_helper.to_array(t).astype(np.float32) for t in g.initializer}
    inputs = [i for i in g.input if i.name not in init]
    if len(inputs) != 1 or shapes[inputs[0].name] != INPUT_SHAPE:
        raise SystemExit('Model input must be one tensor of shape 1x1x64x512')
    if len(g.output) != 1 or shapes[g.output[0].name] != [1, 128]:
        raise SystemExit('Model output must be one tensor of shape 1x128')
    final = g.output[0].name
    nodes = list(g.node)
    consumers = {}
    for i, n in enumerate(nodes):
        for x in n.input:
            consumers.setdefault(x, []).append(i)
    ids, blob, ops, skip = {}, bytearray(), [], set()

    def tid(name):
        return ids.setdefault(name, len(ids))

    def put(arr):
        while len(blob) % 16:
            blob.extend(b'\0')
        offset = len(blob) // 4
        blob.extend(arr.astype('<f4').tobytes())
        return offset

    def attrs(n):
        return {a.name: onnx.helper.get_attribute_value(a) for a in n.attribute}

    def op(kind, **kw):
        base = dict(type=OP[kind], act=0, in0=-1, in1=-1, out=-1, w=0, b=0, cin=0, cout=0,
                    ih=1, iw=1, oh=1, ow=1, k=0, stride_h=0, stride_w=0, pad=0)
        base.update(kw)
        ops.append(base)

    inp = inputs[0].name
    tid(inp)
    l2_source = None
    for i, n in enumerate(nodes):
        if i in skip:
            continue
        a = attrs(n)
        if n.op_type in ('Conv', 'Gemm'):
            w = init[n.input[1]]
            b = init[n.input[2]] if len(n.input) > 2 and n.input[2] else np.zeros(w.shape[0], np.float32)
            out, act = n.output[0], 0
            nxt = consumers.get(out, [])
            if len(nxt) == 1 and nodes[nxt[0]].op_type in ACT:
                an = nodes[nxt[0]]
                if an.op_type == 'HardSigmoid':
                    aa = attrs(an)
                    if abs(aa.get('alpha', .2) - 1 / 6) > 1e-6 or abs(aa.get('beta', .5) - .5) > 1e-6:
                        raise SystemExit('HardSigmoid must use alpha=1/6, beta=0.5')
                act = ACT[an.op_type]
                skip.add(nxt[0])
                out = an.output[0]
            if n.op_type == 'Gemm':
                if a.get('transB', 0) != 1 or a.get('alpha', 1.0) != 1.0 or a.get('beta', 1.0) != 1.0:
                    raise SystemExit('Gemm must be transB=1, alpha=beta=1')
                cin, cout = w.shape[1], w.shape[0]
                op('PWCONV', act=act, in0=tid(n.input[0]), out=tid(out), w=put(block4(w)), b=put(b), cin=cin, cout=cout)
                continue
            ish, osh = shapes[n.input[0]], shapes[n.output[0]]
            k = w.shape[2]
            strides = a.get('strides', [1, 1])
            if w.shape[2] != w.shape[3] or len(strides) != 2 or min(strides) < 1 or len(set(a.get('pads', [0] * 4))) != 1 \
                    or any(d != 1 for d in a.get('dilations', [1, 1])):
                raise SystemExit(f'Unsupported Conv shape in {n.name}')
            sh, sw = strides
            p, grp = a.get('pads', [0])[0], a.get('group', 1)
            cin, cout = ish[1], osh[1]
            if grp == 1 and k == 1 and sh == sw == 1 and p == 0:
                kind = 'PWCONV'
            elif grp == cin == cout:
                if k > 7:
                    raise SystemExit(f'Depthwise kernel exceeds 7x7 in {n.name}')
                kind = 'DWCONV'
            elif grp == 1:
                kind = 'CONV'
            else:
                raise SystemExit(f'Grouped Conv not supported in {n.name}')
            op(kind, act=act, in0=tid(n.input[0]), out=tid(out), w=put(block4(w) if kind == 'PWCONV' else w), b=put(b), cin=cin, cout=cout,
               ih=ish[2], iw=ish[3], oh=osh[2], ow=osh[3], k=k, stride_h=sh, stride_w=sw, pad=p)
        elif n.op_type in ACT:
            raise SystemExit(f'Activation {n.name} does not follow a Conv/Gemm')
        elif n.op_type == 'GlobalAveragePool':
            sh = shapes[n.input[0]]
            op('GAP', in0=tid(n.input[0]), out=tid(n.output[0]), cin=sh[1], cout=sh[1], ih=sh[2], iw=sh[3])
        elif n.op_type == 'ReduceMean':
            ish, osh = shapes[n.input[0]], shapes[n.output[0]]
            if len(ish) != 4 or a.get('axes') != [2] or a.get('keepdims', 1) != 1 or osh != [*ish[:2], 1, ish[3]]:
                raise SystemExit(f'ReduceMean must keep the NCHW height dimension in {n.name}')
            op('MEAN_HEIGHT', in0=tid(n.input[0]), out=tid(n.output[0]), cin=ish[1], cout=ish[1],
               ih=ish[2], iw=ish[3], oh=1, ow=ish[3])
        elif n.op_type == 'Mul':
            x0, x1 = n.input
            scale, data = (x0, x1) if shapes[x0][2] * shapes[x0][3] == 1 else (x1, x0)
            sh = shapes[data]
            if shapes[scale][1] != sh[1] or shapes[scale][2] * shapes[scale][3] != 1:
                raise SystemExit(f'Mul {n.name} is not a per-channel scale')
            op('MULCH', in0=tid(data), in1=tid(scale), out=tid(n.output[0]), cin=sh[1], cout=sh[1], ih=sh[2], iw=sh[3], oh=sh[2], ow=sh[3])
        elif n.op_type == 'Add':
            sh = shapes[n.output[0]]
            if shapes[n.input[0]] != sh or shapes[n.input[1]] != sh:
                raise SystemExit(f'Add {n.name} must not broadcast')
            op('ADD', in0=tid(n.input[0]), in1=tid(n.input[1]), out=tid(n.output[0]), cin=sh[1], cout=sh[1], ih=sh[2], iw=sh[3], oh=sh[2], ow=sh[3])
        elif n.op_type in ('Flatten', 'Cast'):
            ids[n.output[0]] = tid(n.input[0])
        elif n.op_type == 'ReduceL2':
            l2_source = n.input[0]
        elif n.op_type in ('Constant', 'Clip', 'Shape', 'Expand', 'Div'):
            continue        # parts of x / max(||x||, eps), computed by the L2NORM op
        else:
            raise SystemExit(f'Unsupported layer type {n.op_type} ({n.name}); add it to fp32_engine.c first')
    if l2_source is None:
        raise SystemExit('The model must end with L2 normalisation (ReduceL2 ... Div)')
    op('L2NORM', in0=tid(l2_source), out=tid(final), cin=128, cout=128)
    return ops, ids, bytes(blob), tid(inp), tid(final), shapes[inp]


def plan(ops, n_tensors, input_id, output_id, input_shape):
    """Activation arena: tensor sizes, last uses and first-fit offsets (floats, 16-byte aligned)."""
    size = [0] * n_tensors
    born = [0] * n_tensors
    for i, o in enumerate(ops):
        size[o['out']] = o['cout'] * o['oh'] * o['ow']
        born[o['out']] = i
    size[input_id] = int(np.prod(input_shape))
    born[input_id] = -1
    last = [-1] * n_tensors
    for i, o in enumerate(ops):
        for t in (o['in0'], o['in1']):
            if t >= 0:
                last[t] = i
    last[output_id] = len(ops)              # kept for the caller
    offset = [0] * n_tensors
    placed = []
    for t in sorted((t for t in range(n_tensors) if size[t]), key=lambda t: -size[t]):
        need = (size[t] + 3) // 4 * 4
        clashes = sorted((offset[u], offset[u] + (size[u] + 3) // 4 * 4) for u in placed
                         if not (last[u] < born[t] or last[t] < born[u]))
        at = 0
        for lo, hi in clashes:
            if at + need <= lo:
                break
            at = max(at, hi)
        offset[t] = at
        placed.append(t)
    arena = max(offset[t] + (size[t] + 3) // 4 * 4 for t in placed)
    # one zero-padded input plane per depthwise part (FP32_PARTS of them)
    scratch = max([(o['ih'] + 2 * o['pad']) * (o['iw'] + 2 * o['pad']) for o in ops if o['type'] == OP['DWCONV']] + [4])
    # PSRAM weight cache: the largest 1x1 layer whose weights are re-read per pixel tile (see fp32_engine.c)
    def tiles(o):
        hw = o['oh'] * o['ow']; t = max(2, (24576 // (o['cin'] * 4)) & ~1); t = min(t, hw)
        return (hw + t - 1) // t
    wcache = max([((o['cout'] + 3) // 4) * o['cin'] * 4 for o in ops if o['type'] == OP['PWCONV']
                  and tiles(o) > 1 and ((o['cout'] + 3) // 4) * o['cin'] * 16 > 16384] + [4])
    return size, last, offset, arena, (scratch + 3) // 4 * 4, wcache


def write_program(ops, size, last, offset, arena, scratch, wcache, n_tensors, input_id, output_id, weight_floats, sha):
    lines = ['// Generated by tools/fp32_model_export.py. Do not edit.',
             '#pragma once', '#include "fp32_engine.h"',
             f'#define FP32_MODEL_SHA256 "{sha}"', f'#define FP32_MODEL_PIPELINE "{PIPELINE}"',
             f'#define FP32_MODEL_VARIANT "{VARIANT}"',
             f'#define FP32_MODEL_TENSORS {n_tensors}', f'#define FP32_MODEL_INPUT {input_id}',
             f'#define FP32_MODEL_OUTPUT {output_id}', f'#define FP32_MODEL_OPS {len(ops)}',
             f'#define FP32_MODEL_WEIGHT_FLOATS {weight_floats}', f'#define FP32_MODEL_ARENA_FLOATS {arena}', f'#define FP32_MODEL_SCRATCH_FLOATS {scratch}', f'#define FP32_MODEL_WCACHE_FLOATS {wcache}',
             '// 1x1 / Gemm weights are stored blocked: [ceil(cout/4)][cin][4].',
             'static const fp32_op_t fp32_model_ops[FP32_MODEL_OPS] = {']
    lines += ['  {' + ','.join(str(o[k]) for k in FIELDS) + '},' for o in ops]
    lines += ['};',
              'static const int32_t fp32_model_tensor_size[FP32_MODEL_TENSORS] = {' + ','.join(map(str, size)) + '};',
              'static const int32_t fp32_model_tensor_offset[FP32_MODEL_TENSORS] = {' + ','.join(map(str, offset)) + '};', '']
    PROGRAM.write_text('\n'.join(lines), encoding='utf-8')


def make_fixtures(src):
    """ONNX Runtime reference for the existing camera pipeline self-test sheet."""
    import onnxruntime as ort
    sess = ort.InferenceSession(str(src), providers=['CPUExecutionProvider'])
    name = sess.get_inputs()[0].name
    fixture = ROOT / 'test_data_v1/selftest/expected_sheet_gray8.bin'
    gray = np.frombuffer(fixture.read_bytes(), dtype=np.uint8).astype(np.float32).reshape(INPUT_SHAPE)
    x = (gray / np.float32(255) - np.float32(0.5)) / np.float32(0.5)
    e = sess.run(None, {name: x})[0][0].astype('<f4')
    FIXTURES.mkdir(exist_ok=True)
    target = FIXTURES / 'expected_selftest_fp32.bin'
    # Another ONNX Runtime build moves the last bits (~1e-7); keep the reference the board was checked with.
    if target.exists() and np.abs(np.frombuffer(target.read_bytes(), '<f4') - e).max() <= 1e-6:
        e = np.frombuffer(target.read_bytes(), '<f4')
    else:
        target.write_bytes(e.tobytes())
    return {'selftest': [round(float(v), 6) for v in e[:4]]}


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--variant', choices=sorted(VARIANTS), default='C')
    parser.add_argument('onnx', nargs='?', type=Path)
    args = parser.parse_args()
    select(args.variant)
    src = args.onnx or MODEL
    ops, ids, blob, input_id, output_id, input_shape = convert(src)
    n_tensors = max(ids.values()) + 1
    size, last, offset, arena, scratch, wcache = plan(ops, n_tensors, input_id, output_id, input_shape)
    WEIGHTS.write_bytes(blob)
    sha = hashlib.sha256(blob).hexdigest()
    write_program(ops, size, last, offset, arena, scratch, wcache, n_tensors, input_id, output_id, len(blob) // 4, sha)
    macs = sum(o['cout'] * o['oh'] * o['ow'] * (o['k'] ** 2 if o['type'] == OP['DWCONV'] else o['cin'] * max(1, o['k']) ** 2)
               for o in ops if o['type'] in (OP['CONV'], OP['DWCONV'], OP['PWCONV']))
    interface = {
        'pipeline': PIPELINE, 'format': 'fp32_engine_b4 (1x1 weights blocked by 4 output channels)', 'source_onnx': src.name,
        'source_onnx_sha256': hashlib.sha256(src.read_bytes()).hexdigest(),
        'model_sha256': sha, 'weights_file': WEIGHTS.name, 'weight_bytes': len(blob), 'weight_location': 'flash (memory-mapped, not copied)',
        'activation_arena_bytes': arena * 4, 'depthwise_scratch_bytes': scratch * 4 * 2, 'weight_cache_bytes': wcache * 4, 'activation_location': 'PSRAM', 'layers': len(ops), 'multiply_adds': macs,
        'preprocessing': {'resize_mode': 'none',
                          'normalization': '(gray / 255 - 0.5) / 0.5', 'source': 'Rubber Sheet 512x64'},
        'input': {'dtype': 'float32', 'shape': INPUT_SHAPE, 'layout': 'NCHW', 'bytes': int(np.prod(INPUT_SHAPE)) * 4},
        'output': {'name': 'embedding', 'dtype': 'float32', 'shape': [1, 128], 'bytes': 512, 'l2_normalized': True},
        'target': 'esp32s3 (hardware FPU, single precision)',
    }
    interface['fixtures'] = make_fixtures(src)
    INTERFACE.write_text(json.dumps(interface, indent=2) + '\n', encoding='utf-8')
    print(f'FP32 model exported: {len(ops)} layers, weights {len(blob):,} bytes, activation arena {arena * 4:,} bytes, '
          f'{macs:,} multiply-adds, sha256 {sha[:16]}. Rebuild the firmware with ESP-IDF.')


if __name__ == '__main__':
    main()
