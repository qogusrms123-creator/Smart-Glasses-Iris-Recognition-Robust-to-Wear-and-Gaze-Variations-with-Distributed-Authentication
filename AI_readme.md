# AI Resources

Selected source files, representative trained models, configurations, and result summaries from the iris AI development history.

Download [AI_Resources.zip](AI_Resources.zip) and extract it. The milestone folders and file paths below are relative to the extracted `AI_Resources/` folder. The ZIP also includes this English guide and `SOURCE_MANIFEST.csv`.

## Development milestones

| Folder | Main change |
| --- | --- |
| `01_Baseline_B0_B1` | Original iris-image baseline |
| `02_B2_ROI` | ROI-matched B2 |
| `03_B2_Native_RubberSheet` | Native 512 x 64 rubber-sheet input |
| `04_B4_Position_Preserving` | B4 spatial feature heads: Base, A, B, C |
| `05_C1_B4_C` | First C model: archived as B4 C |
| `06_C2_Continued` | C continued from epoch 283 |
| `07_AI_S1_S2_C2` | Learned pupil detection, segmentation, and retrained embedding |
| `08_Final_S2Lite_INT8` | Lightweight segmentation and deployed INT8 models |

## Reading and reuse notes

- Folder numbers follow the development milestones, not every experimental revision.
- C1 is a collection alias for the first B4 C model. The original archive uses C and C(2).
- C(2), scratch-trained C2, and the final deployed C2 are separate artifacts. Match preprocessing, weights, and thresholds when using them.
- Tensor dimensions use height x width: the native 512 x 64 image has tensor shape [N, 1, 64, 512].
- Code and model files are preserved as archived. Some scripts retain original absolute paths, external assets, or references to files omitted from this focused resource collection.
- Raw CASIA images, generated image datasets, personal captures, virtual environments, SDKs, build caches, last checkpoints, and duplicate bundles are omitted.
- This is a curated reference archive. It does not independently rerun training, model inference, or board measurements. Historical validation and test results remain labeled by their source protocol.
- Existing dependencies and third-party model/data terms still apply. ROI teacher asset license files are retained in folder 02.
- SOURCE_MANIFEST.csv lists the original workspace path (or ZIP member), byte size, and SHA-256 of every selected file.

## File guide

### 01_Baseline_B0_B1: Original iris-image baseline

B0 records the initial configuration; B1 adds augmentation and longer training on ordinary iris images. The representative B1 checkpoint comes from the archived 190-epoch-best bundle. There is no separately selected B0 weight file in this collection. Input tensors are grayscale 300 x 225; outputs are 128-dimensional embeddings.

| File | Key content |
| --- | --- |
| `training/src/iris_ai/__init__.py` | Python package initialization. |
| `training/src/iris_ai/__main__.py` | Module command-line entry point. |
| `training/src/iris_ai/cli.py` | Training, evaluation, and export command dispatch. |
| `training/src/iris_ai/config.py` | Configuration loading and validation. |
| `training/src/iris_ai/data/__init__.py` | Python package initialization. |
| `training/src/iris_ai/data/dataset.py` | Image loading, split handling, and training samples. |
| `training/src/iris_ai/data/manifest.py` | Dataset indexing, subject splits, and duplicate checks. |
| `training/src/iris_ai/data/preprocess.py` | Image normalization, resizing, and input preparation. |
| `training/src/iris_ai/data/sampler.py` | Identity-aware sampling for metric learning. |
| `training/src/iris_ai/deployment/__init__.py` | Python package initialization. |
| `training/src/iris_ai/deployment/export.py` | ONNX export and numerical parity checks. |
| `training/src/iris_ai/deployment/infer.py` | Model loading and feature extraction for inference. |
| `training/src/iris_ai/deployment/int8.py` | INT8 conversion and quantization evaluation. |
| `training/src/iris_ai/evaluation/__init__.py` | Python package initialization. |
| `training/src/iris_ai/evaluation/metrics.py` | Cosine verification metrics and FAR/TAR/EER calculations. |
| `training/src/iris_ai/evaluation/verify.py` | Enrollment/query comparisons and operating thresholds. |
| `training/src/iris_ai/models/__init__.py` | Python package initialization. |
| `training/src/iris_ai/models/embedding.py` | Backbone, embedding head, and L2-normalized feature output. |
| `training/src/iris_ai/training/__init__.py` | Python package initialization. |
| `training/src/iris_ai/training/loss.py` | Triplet metric-learning objective and negative selection. |
| `training/src/iris_ai/training/parallel.py` | Parallel training and device setup. |
| `training/src/iris_ai/training/train.py` | Training loop, best-checkpoint selection, and resume state. |
| `training/src/iris_ai/utils.py` | Shared reproducibility and file utilities. |
| `training/pyproject.toml` | Package metadata and baseline training dependencies. |
| `training/configs/b0.yaml` | Initial B0 baseline settings. |
| `training/configs/b1.yaml` | B1 augmentation-enabled settings. |
| `training/configs/b1_225x300_1000_single.yaml` | Single-GPU B1 settings for the full subject set. |
| `training/configs/b1_225x300_resume135_lr5e4.yaml` | Lower-learning-rate continuation after epoch 135. |
| `representative_run/config.yaml` | Recorded model, preprocessing, optimizer, and training settings. |
| `representative_run/val_thresholds.json` | Validation-selected cosine thresholds tied to the best checkpoint. |
| `representative_run/history.jsonl` | Per-epoch training and validation history. |
| `representative_run/best.pt` | Best saved PyTorch checkpoint for this historical run. |

### 02_B2_ROI: ROI-matched B2

Training crops were matched to the camera ROI before letterboxing into the existing image model. The representative export is the epoch-206 B2 model. The archived FP32 validation EER is about 0.89%; the S3 full-INT8 PC simulation is about 3.62% and is not a physical-board accuracy measurement. The embedding/training engine follows the baseline package; this folder preserves the changed ROI preparation, settings, and exports.

| File | Key content |
| --- | --- |
| `preprocessing/camera_fixed_roi.py` | Apply the fixed camera ROI to a frame. |
| `preprocessing/prepare_dataset.py` | Generate training crops using the reference iris framing. |
| `preprocessing/probe.py` | Inspect segmentation geometry used to choose the ROI. |
| `preprocessing/profile.json` | Reference ROI coordinates and crop geometry. |
| `preprocessing/assets/LICENSE-APACHE.md` | Original segmentation asset license terms. |
| `preprocessing/assets/LICENSE-MIT.md` | Original segmentation asset license terms. |
| `preprocessing/assets/README.md` | Original segmentation asset attribution and license information. |
| `training_result/config.yaml` | Recorded model, preprocessing, optimizer, and training settings. |
| `training_result/val_thresholds.json` | Validation-selected cosine thresholds tied to the best checkpoint. |
| `training_result/history.jsonl` | Per-epoch training and validation history. |
| `training_result/run_status.json` | Run completion and best-checkpoint status. |
| `models/b2_epoch206_fp32.onnx` | Representative epoch-206 FP32 ROI embedding model. |
| `models/b2_epoch206_int8_s3.espdl` | ESP32-S3 INT8 version of the ROI model. |
| `results/validation_summary.json` | FP32 versus S3 INT8 PC-simulation accuracy summary. |
| `results/export_config.json` | Settings used when exporting the epoch-206 checkpoint. |

### 03_B2_Native_RubberSheet: Native 512 x 64 rubber-sheet input

The iris annulus is unwrapped into a 512 x 64 rubber sheet. Native training keeps that shape instead of letterboxing it to 225 x 300. The separate native run selected epoch 278 and recorded validation EER about 2.24%; it is a different run from the ROI model above.

| File | Key content |
| --- | --- |
| `training/src/iris_ai/__init__.py` | Python package initialization. |
| `training/src/iris_ai/__main__.py` | Module command-line entry point. |
| `training/src/iris_ai/cli.py` | Training, evaluation, and export command dispatch. |
| `training/src/iris_ai/config.py` | Configuration loading and validation. |
| `training/src/iris_ai/data/__init__.py` | Python package initialization. |
| `training/src/iris_ai/data/dataset.py` | Image loading, split handling, and training samples. |
| `training/src/iris_ai/data/manifest.py` | Dataset indexing, subject splits, and duplicate checks. |
| `training/src/iris_ai/data/preprocess.py` | Image normalization, resizing, and input preparation. |
| `training/src/iris_ai/data/sampler.py` | Identity-aware sampling for metric learning. |
| `training/src/iris_ai/deployment/__init__.py` | Python package initialization. |
| `training/src/iris_ai/deployment/export.py` | ONNX export and numerical parity checks. |
| `training/src/iris_ai/deployment/infer.py` | Model loading and feature extraction for inference. |
| `training/src/iris_ai/deployment/int8.py` | INT8 conversion and quantization evaluation. |
| `training/src/iris_ai/deployment/s3.py` | ESP32-S3 model export support. |
| `training/src/iris_ai/evaluation/__init__.py` | Python package initialization. |
| `training/src/iris_ai/evaluation/metrics.py` | Cosine verification metrics and FAR/TAR/EER calculations. |
| `training/src/iris_ai/evaluation/verify.py` | Enrollment/query comparisons and operating thresholds. |
| `training/src/iris_ai/models/__init__.py` | Python package initialization. |
| `training/src/iris_ai/models/embedding.py` | Backbone, embedding head, and L2-normalized feature output. |
| `training/src/iris_ai/training/__init__.py` | Python package initialization. |
| `training/src/iris_ai/training/loss.py` | Triplet metric-learning objective and negative selection. |
| `training/src/iris_ai/training/parallel.py` | Parallel training and device setup. |
| `training/src/iris_ai/training/train.py` | Training loop, best-checkpoint selection, and resume state. |
| `training/src/iris_ai/utils.py` | Shared reproducibility and file utilities. |
| `training/requirements.txt` | Dependencies for training. |
| `training/requirements-export.txt` | Additional ONNX/export dependencies. |
| `training/configs/b2_board.yaml` | Legacy board-sized rubber-sheet comparison settings. |
| `training/configs/b2_native.yaml` | Native 512 x 64 rubber-sheet training settings. |
| `training/scripts/prepare_data.py` | Prepare rubber-sheet inputs and dataset indexes. |
| `training/scripts/preflight.py` | Check the data and training environment before a run. |
| `representative_run/best.pt` | Best PyTorch checkpoint from native rubber-sheet training. |
| `representative_run/config.yaml` | Recorded native-run training settings. |
| `representative_run/history.jsonl` | Per-epoch history of the native training run. |
| `representative_run/val_thresholds.json` | Validation thresholds associated with the native best checkpoint. |

### 04_B4_Position_Preserving: B4 spatial feature heads: Base, A, B, C

B4 preserves iris position information in an 8 x 16 feature map. A pools vertically and retains 16 horizontal bins; B retains the vertical dimension too; C widens the A backbone to 1.25. This folder contains the shared training engine, all four architecture configurations, the trained A export, and A/B result summaries. The trained C export is in the next folder. B weights and duplicate training snapshots are omitted.

| File | Key content |
| --- | --- |
| `training/src/iris_ai/__init__.py` | Python package initialization. |
| `training/src/iris_ai/__main__.py` | Module command-line entry point. |
| `training/src/iris_ai/cli.py` | Training, evaluation, and export command dispatch. |
| `training/src/iris_ai/config.py` | Configuration loading and validation. |
| `training/src/iris_ai/data/__init__.py` | Python package initialization. |
| `training/src/iris_ai/data/dataset.py` | Image loading, split handling, and training samples. |
| `training/src/iris_ai/data/manifest.py` | Dataset indexing, subject splits, and duplicate checks. |
| `training/src/iris_ai/data/preprocess.py` | Image normalization, resizing, and input preparation. |
| `training/src/iris_ai/data/sampler.py` | Identity-aware sampling for metric learning. |
| `training/src/iris_ai/deployment/__init__.py` | Python package initialization. |
| `training/src/iris_ai/deployment/export.py` | ONNX export and numerical parity checks. |
| `training/src/iris_ai/deployment/infer.py` | Model loading and feature extraction for inference. |
| `training/src/iris_ai/deployment/int8.py` | INT8 conversion and quantization evaluation. |
| `training/src/iris_ai/deployment/s3.py` | ESP32-S3 model export support. |
| `training/src/iris_ai/evaluation/__init__.py` | Python package initialization. |
| `training/src/iris_ai/evaluation/curves.py` | Export per-epoch learning-curve tables and plots. |
| `training/src/iris_ai/evaluation/metrics.py` | Cosine verification metrics and FAR/TAR/EER calculations. |
| `training/src/iris_ai/evaluation/rotation.py` | Horizontal-roll robustness and multi-enrollment evaluation. |
| `training/src/iris_ai/evaluation/verify.py` | Enrollment/query comparisons and operating thresholds. |
| `training/src/iris_ai/models/__init__.py` | Python package initialization. |
| `training/src/iris_ai/models/embedding.py` | Backbone, embedding head, and L2-normalized feature output. |
| `training/src/iris_ai/models/profile.py` | Compute model feature shapes, parameter counts, and MACs. |
| `training/src/iris_ai/training/__init__.py` | Python package initialization. |
| `training/src/iris_ai/training/loss.py` | Triplet metric-learning objective and negative selection. |
| `training/src/iris_ai/training/parallel.py` | Parallel training and device setup. |
| `training/src/iris_ai/training/train.py` | Training loop, best-checkpoint selection, and resume state. |
| `training/src/iris_ai/utils.py` | Shared reproducibility and file utilities. |
| `training/pyproject.toml` | B4 package metadata and dependencies. |
| `training/requirements.txt` | B4 training/export dependency list. |
| `training/requirements-export.txt` | B4 training/export dependency list. |
| `training/configs/b4_base.yaml` | B4 base architecture and training settings. |
| `training/configs/b4_A.yaml` | B4 A architecture and training settings. |
| `training/configs/b4_B.yaml` | B4 B architecture and training settings. |
| `training/configs/b4_C.yaml` | B4 C architecture and training settings. |
| `training/scripts/profile_models.py` | Measure feature shapes, parameter counts, and MACs. |
| `training/scripts/evaluate_comparison.py` | Compare verification accuracy and horizontal-roll robustness. |
| `training/scripts/run_train.sh` | Launch B4 training with the selected configuration. |
| `training/scripts/export_onnx.sh` | Export a trained B4 checkpoint to FP32 ONNX. |
| `results/A/config.yaml` | Recorded model, preprocessing, optimizer, and training settings. |
| `results/A/val_thresholds.json` | Validation-selected cosine thresholds tied to the best checkpoint. |
| `results/A/model_profile.json` | Model dimensions, parameters, and compute profile. |
| `results/A/learning_curve.csv` | Per-epoch training and validation measurements. |
| `results/A/learning_curve.png` | Recorded training and validation learning curves. |
| `results/A/run_status.json` | Run completion and best-checkpoint status. |
| `results/B/config.yaml` | Recorded model, preprocessing, optimizer, and training settings. |
| `results/B/val_thresholds.json` | Validation-selected cosine thresholds tied to the best checkpoint. |
| `results/B/model_profile.json` | Model dimensions, parameters, and compute profile. |
| `results/B/learning_curve.csv` | Per-epoch training and validation measurements. |
| `results/B/learning_curve.png` | Recorded training and validation learning curves. |
| `results/B/run_status.json` | Run completion and best-checkpoint status. |
| `models/iris_fp32_A.onnx` | Trained B4-A FP32 embedding model. |

### 05_C1_B4_C: First C model: archived as B4 C

C1 is an organizational alias here for the first B4 C model; the original files call it C, not C1. It uses the B4-C architecture and selected epoch 283 of the 300-epoch run (validation EER about 1.12%). Use the shared architecture and training code in 04_B4_Position_Preserving.

| File | Key content |
| --- | --- |
| `training_result/config.yaml` | Recorded model, preprocessing, optimizer, and training settings. |
| `training_result/val_thresholds.json` | Validation-selected cosine thresholds tied to the best checkpoint. |
| `training_result/model_profile.json` | Model dimensions, parameters, and compute profile. |
| `training_result/learning_curve.csv` | Per-epoch training and validation measurements. |
| `training_result/learning_curve.png` | Recorded training and validation learning curves. |
| `training_result/run_status.json` | Run completion and best-checkpoint status. |
| `models/iris_fp32_C.onnx` | FP32 ONNX export of the first B4-C best checkpoint. |
| `models/interface_fp32.json` | B4-C input/output and board model contract. |
| `models/onnx_metadata.json` | Checkpoint provenance and ONNX conversion checks. |

### 06_C2_Continued: C continued from epoch 283

The original records call this C(2) or B4_C2. Training resumed from C epoch 283 at learning rate 3e-4 toward epoch 500; the selected checkpoint is epoch 305. Architecture and board resource cost remain the same as C. Validation EER is about 1.06%; held-out rubber-sheet test EER is about 1.98% for both C and C(2). This continued model is distinct from the later C2 model retrained on AI-extracted rubber sheets in folder 07.

| File | Key content |
| --- | --- |
| `training_result/config.yaml` | Recorded model, preprocessing, optimizer, and training settings. |
| `training_result/val_thresholds.json` | Validation-selected cosine thresholds tied to the best checkpoint. |
| `training_result/model_profile.json` | Model dimensions, parameters, and compute profile. |
| `training_result/learning_curve.csv` | Per-epoch training and validation measurements. |
| `training_result/learning_curve.png` | Recorded training and validation learning curves. |
| `training_result/run_status.json` | Run completion and best-checkpoint status. |
| `training_result/resume_summary.json` | Continuation settings and selected result summary. |
| `training_result/resume_provenance.json` | Original checkpoint and resume provenance. |
| `training_result/baseline_reproduction.json` | Reproduced C epoch-283 validation baseline. |
| `models/iris_fp32_C2.onnx` | FP32 ONNX export of the continued C(2) checkpoint. |
| `models/interface_fp32.json` | Continued-model input/output and board contract. |
| `models/onnx_metadata.json` | Continued checkpoint provenance and conversion checks. |
| `results/compare_c_c2_20261203.json` | Recorded C versus C(2) validation/test comparison, perturbations, and uncertainty estimates. |

### 07_AI_S1_S2_C2: Learned pupil detection, segmentation, and retrained embedding

The pipeline changes to S1 pupil detection -> S2 fine segmentation -> ellipse/quality checks -> 512 x 64 rubber sheet -> C2 embedding. The latest Kaggle notebooks train S1/S2 from scratch using teacher masks and train C2 from scratch on the new AI-extracted sheets. Earlier local fine-tuning paths are still present in the source. The selected FP32 models are the finished scratch-training exports; c2.json records epoch 253. The V5 flow file preserves the earlier readiness checks and multi-frame selection reference. Teacher weights and raw images are external dependencies; the teacher asset is not bundled.

| File | Key content |
| --- | --- |
| `training/iris_training/__init__.py` | Python package initialization. |
| `training/iris_training/common.py` | Shared image, path, and serialization utilities. |
| `training/iris_training/data.py` | Source indexing, teacher masks, crops, and training inputs. |
| `training/iris_training/flow.py` | Pupil/iris geometry, quality checks, rubber sheets, and embeddings. |
| `training/iris_training/kaggle.py` | Kaggle input discovery and dataset preparation helpers. |
| `training/iris_training/models.py` | Trainable S1/S2 networks and model restoration. |
| `training/iris_training/outputs.py` | Inference overlays, masks, rubber sheets, and result files. |
| `training/iris_training/runtime.py` | IrisExtractor inference API for image-to-feature processing. |
| `training/iris_training/training.py` | S1/S2 training, checkpoint resume, evaluation, and export. |
| `training/c2_training/src/iris_ai/__init__.py` | Python package initialization. |
| `training/c2_training/src/iris_ai/__main__.py` | Module command-line entry point. |
| `training/c2_training/src/iris_ai/cli.py` | Training, evaluation, and export command dispatch. |
| `training/c2_training/src/iris_ai/config.py` | Configuration loading and validation. |
| `training/c2_training/src/iris_ai/data/__init__.py` | Python package initialization. |
| `training/c2_training/src/iris_ai/data/dataset.py` | Image loading, split handling, and training samples. |
| `training/c2_training/src/iris_ai/data/manifest.py` | Dataset indexing, subject splits, and duplicate checks. |
| `training/c2_training/src/iris_ai/data/preprocess.py` | Image normalization, resizing, and input preparation. |
| `training/c2_training/src/iris_ai/data/sampler.py` | Identity-aware sampling for metric learning. |
| `training/c2_training/src/iris_ai/deployment/__init__.py` | Python package initialization. |
| `training/c2_training/src/iris_ai/deployment/export.py` | ONNX export and numerical parity checks. |
| `training/c2_training/src/iris_ai/deployment/infer.py` | Model loading and feature extraction for inference. |
| `training/c2_training/src/iris_ai/deployment/int8.py` | INT8 conversion and quantization evaluation. |
| `training/c2_training/src/iris_ai/deployment/s3.py` | ESP32-S3 model export support. |
| `training/c2_training/src/iris_ai/evaluation/__init__.py` | Python package initialization. |
| `training/c2_training/src/iris_ai/evaluation/curves.py` | Export per-epoch learning-curve tables and plots. |
| `training/c2_training/src/iris_ai/evaluation/metrics.py` | Cosine verification metrics and FAR/TAR/EER calculations. |
| `training/c2_training/src/iris_ai/evaluation/rotation.py` | Horizontal-roll robustness and multi-enrollment evaluation. |
| `training/c2_training/src/iris_ai/evaluation/verify.py` | Enrollment/query comparisons and operating thresholds. |
| `training/c2_training/src/iris_ai/models/__init__.py` | Python package initialization. |
| `training/c2_training/src/iris_ai/models/embedding.py` | Backbone, embedding head, and L2-normalized feature output. |
| `training/c2_training/src/iris_ai/models/profile.py` | Compute model feature shapes, parameter counts, and MACs. |
| `training/c2_training/src/iris_ai/training/__init__.py` | Python package initialization. |
| `training/c2_training/src/iris_ai/training/loss.py` | Triplet metric-learning objective and negative selection. |
| `training/c2_training/src/iris_ai/training/parallel.py` | Parallel training and device setup. |
| `training/c2_training/src/iris_ai/training/train.py` | Training loop, best-checkpoint selection, and resume state. |
| `training/c2_training/src/iris_ai/utils.py` | Shared reproducibility and file utilities. |
| `training/run.py` | S1/S2 preparation, training, evaluation, export, and inference CLI. |
| `training/c2.py` | Entry point for C2 metric-learning training. |
| `training/requirements.txt` | Segmentation and extraction dependencies. |
| `training/requirements-c2.txt` | Additional C2 training dependencies. |
| `training/configs/c2_ai.yaml` | C2 settings for AI-extracted rubber-sheet training. |
| `training/Kaggle/01_prepare_masks.ipynb` | Prepare teacher masks and reviewable segmentation inputs. |
| `training/Kaggle/02_train_s1_s2.ipynb` | Train S1 and S2 from scratch on prepared masks. |
| `training/Kaggle/03_train_c2_from_scratch.ipynb` | Build AI-derived rubber sheets and train a new C2 embedding model. |
| `trained_models/s1.onnx` | Trained FP32 S1 model. |
| `trained_models/s1.json` | Model shape, normalization, checkpoint identity, and ONNX parity metadata. |
| `trained_models/s2.onnx` | Trained FP32 S2 model. |
| `trained_models/s2.json` | Model shape, normalization, checkpoint identity, and ONNX parity metadata. |
| `trained_models/c2.onnx` | Trained FP32 C2 model. |
| `trained_models/c2.json` | Model shape, normalization, checkpoint identity, and ONNX parity metadata. |
| `trained_models/val_thresholds.json` | C2 validation thresholds associated with the exported checkpoint. |
| `v5_reference/iris_flow.py` | Earlier V5 readiness, geometry, quality, frame selection, and averaging reference. |
| `v5_reference/flow_demo.py` | Visualize extraction and quality decisions for input image folders. |
| `training/scripts/server_example.py` | Example integration of IrisExtractor with JPEG processing. |

### 08_Final_S2Lite_INT8: Lightweight segmentation and deployed INT8 models

S2 Lite reduces fine-segmentation compute by producing 4 x 80 x 80 logits, then resizing logits to 160 x 160. Training uses teacher masks and the previous S2 predictions. The three .espdl files are copied from the archived final V9 model set: S1 pupil detector, S2 Lite, and C2 embedding. Their origin differs from the scratch FP32 exports in folder 07; this collection does not claim they share checkpoint weights. The archived S2 Lite evaluation uses V6 C2 FP32 for downstream embedding and reports test EER about 1.23% with S2 Lite INT8. It is not an end-to-end INT8 accuracy result. V10 AI integration sources show how these stages are invoked on the device.

| File | Key content |
| --- | --- |
| `코드/s2lite.py` | S2 Lite architecture, training, ONNX/ESP-DL export, and evaluation; retains original external paths. |
| `결과/s2lite.onnx` | S2 Lite FP32 ONNX export. |
| `결과/s2lite_train_log.json` | Recorded S2 Lite training history. |
| `결과/평가.json` | Recorded S2/S2 Lite FP32 and S3 INT8 comparison. |
| `deployed_models/crop1_pupil_int8.espdl` | Final archived S1 INT8 pupil detector for ESP32-S3. |
| `deployed_models/s2lite_int8.espdl` | Final archived S2 Lite INT8 segmentation model for ESP32-S3. |
| `deployed_models/c2_int8.espdl` | Final archived C2 INT8 128-dimensional embedding model for ESP32-S3. |
| `device_integration/v6_models.cpp` | ESP-DL model loading and inference for S1, S2 Lite, and C2. |
| `device_integration/v6_models.h` | C/C++ model-inference interfaces. |
| `device_integration/v6_flow.c` | Device-side extraction flow, geometry, quality checks, and embedding preparation. |
| `device_integration/v6_flow.h` | Device-side extraction flow structures and interfaces. |
| `device_integration/c2_preproc.c` | Embedded preprocessing for the C2 input. |

### Collection index

| File | Key content |
| --- | --- |
| `AI_readme.md` | English milestone summary and per-file content guide. |
| `SOURCE_MANIFEST.csv` | Source locations, descriptions, file sizes, and integrity hashes. |
