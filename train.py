"""
AfriEye DR detection model (5-class diabetic retinopathy grading).
 
Pipeline (matches the architecture diagram):
  Retinal fundus images -> Preprocessing (resize / normalize / augment)
  -> CNN feature extraction (MobileNetV2, MobileNetV3Small, NASNetMobile,
     or EfficientNetB0)
  -> Classification layers (Dense + Dropout + Softmax)
  -> 5 classes: No DR, Mild, Moderate, Severe, Proliferative DR
 
Expected data: a CSV with columns `id_code` and `diagnosis` (0-4), as in APTOS 2019,
plus a folder of images named <id_code>.png/.jpg. To combine APTOS + IDRiD + Messidor,
merge them into one CSV (and one image folder, or use absolute paths in `id_code`).
 
Example:
  python train.py --csv train.csv --img-dir train_images --backbone mobilenetv3small \
      --weights imagenet --epochs-head 5 --epochs-finetune 20

Each backbone is written to its own subdirectory under --out-dir (outputs/<backbone>
by default), so training a second architecture will not overwrite the first.
"""
import argparse
import json
from pathlib import Path
 
import numpy as np
import pandas as pd
import tensorflow as tf
from sklearn.metrics import classification_report, cohen_kappa_score, confusion_matrix
from sklearn.model_selection import train_test_split
from sklearn.utils.class_weight import compute_class_weight
from tensorflow.keras import layers
 
CLASS_NAMES = ["No DR", "Mild", "Moderate", "Severe", "Proliferative DR"]
NUM_CLASSES = len(CLASS_NAMES)
IMG_EXTS = (".png", ".jpg", ".jpeg", ".tif", ".tiff")
 
 
# --------------------------------------------------------------------------- #
# Preprocessing
# --------------------------------------------------------------------------- #
def ben_graham(img: np.ndarray, size: int) -> np.ndarray:
    """Ben Graham contrast enhancement (Kaggle DR 2015 winner). Input/output: float32 0-255."""
    import cv2
 
    img = np.ascontiguousarray(img, dtype=np.float32)
    blur = cv2.GaussianBlur(img, (0, 0), size / 30)
    out = cv2.addWeighted(img, 4, blur, -4, 128)
    return np.clip(out, 0, 255).astype(np.float32)
 
 
def load_image(path, size: int, ben: bool):
    raw = tf.io.read_file(path)
    img = tf.io.decode_image(raw, channels=3, expand_animations=False)
    img = tf.image.resize(img, (size, size))  # float32, 0-255
    if ben:
        img = tf.numpy_function(lambda x: ben_graham(x, size), [img], tf.float32)
    img.set_shape((size, size, 3))
    return img
 
 
def build_augmenter() -> tf.keras.Sequential:
    # Fundus images: flips and rotations are label-preserving; keep colour jitter mild.
    return tf.keras.Sequential(
        [
            layers.RandomFlip("horizontal_and_vertical"),
            layers.RandomRotation(0.08),
            layers.RandomZoom(0.1),
            layers.RandomContrast(0.1),
            layers.RandomBrightness(0.1, value_range=(0, 255)),
        ],
        name="augmentation",
    )
 
 
def make_dataset(paths, labels, size, batch, ben, training, augmenter=None):
    ds = tf.data.Dataset.from_tensor_slices((paths, labels))
    if training:
        ds = ds.shuffle(len(paths), seed=42, reshuffle_each_iteration=True)
    ds = ds.map(
        lambda p, y: (load_image(p, size, ben), y),
        num_parallel_calls=tf.data.AUTOTUNE,
    )
    ds = ds.batch(batch)
    if training and augmenter is not None:
        ds = ds.map(
            lambda x, y: (tf.clip_by_value(augmenter(x, training=True), 0.0, 255.0), y),
            num_parallel_calls=tf.data.AUTOTUNE,
        )
    return ds.prefetch(tf.data.AUTOTUNE)
 
 
# --------------------------------------------------------------------------- #
# Model
# --------------------------------------------------------------------------- #
def build_model(backbone: str, size: int, weights, dense_units=256, dropout=0.4):
    """Input is raw 0-255 RGB; normalization is part of the model so inference is simple."""
    inp = layers.Input((size, size, 3), name="fundus")
    if backbone == "mobilenetv2":
        x = layers.Rescaling(1 / 127.5, offset=-1, name="normalize")(inp)  # -> [-1, 1]
        base = tf.keras.applications.MobileNetV2(
            include_top=False, weights=weights, input_shape=(size, size, 3)
        )
    elif backbone == "mobilenetv3small":
        # Keras MobileNetV3 includes its own 0-255 -> [-1, 1] preprocessing.
        x = layers.Identity(name="normalize")(inp)
        base = tf.keras.applications.MobileNetV3Small(
            include_top=False, weights=weights, input_shape=(size, size, 3),
            include_preprocessing=True,
        )
    elif backbone == "nasnetmobile":
        x = layers.Rescaling(1 / 127.5, offset=-1, name="normalize")(inp)
        base = tf.keras.applications.NASNetMobile(
            include_top=False, weights=weights, input_shape=(size, size, 3)
        )
    elif backbone == "efficientnetb0":
        x = layers.Identity(name="normalize")(inp)  # EfficientNet rescales internally (0-255)
        base = tf.keras.applications.EfficientNetB0(
            include_top=False, weights=weights, input_shape=(size, size, 3)
        )
    else:
        raise ValueError(f"Unknown backbone: {backbone}")
 
    x = base(x)
    x = layers.GlobalAveragePooling2D(name="gap")(x)
    x = layers.Dense(dense_units, activation="relu", name="dense")(x)
    x = layers.Dropout(dropout, name="dropout")(x)
    out = layers.Dense(NUM_CLASSES, activation="softmax", name="dr_grade")(x)
    return tf.keras.Model(inp, out, name=f"afrieye_dr_{backbone}"), base
 
 
# --------------------------------------------------------------------------- #
# Data / evaluation helpers
# --------------------------------------------------------------------------- #
def resolve_paths(df: pd.DataFrame, img_dir: Path) -> pd.DataFrame:
    def find(code):
        code = str(code)
        p = Path(code)
        if p.suffix.lower() in IMG_EXTS and p.exists():
            return str(p)
        for ext in IMG_EXTS:
            cand = img_dir / f"{code}{ext}"
            if cand.exists():
                return str(cand)
        cand = img_dir / code
        return str(cand) if cand.exists() else None
 
    df = df.copy()
    df["path"] = df["id_code"].map(find)
    missing = df["path"].isna().sum()
    if missing:
        print(f"WARNING: {missing} images listed in the CSV were not found and are dropped.")
    return df.dropna(subset=["path"]).reset_index(drop=True)
 
 
def evaluate(model, ds, y_true, out_dir: Path, split: str):
    probs = model.predict(ds, verbose=0)
    y_pred = probs.argmax(1)
    qwk = cohen_kappa_score(y_true, y_pred, weights="quadratic")
    acc = float((y_true == y_pred).mean())
 
    # Referable DR = moderate or worse (grade >= 2), the usual screening threshold.
    ref_true, ref_pred = y_true >= 2, y_pred >= 2
    tp = int((ref_true & ref_pred).sum())
    fn = int((ref_true & ~ref_pred).sum())
    tn = int((~ref_true & ~ref_pred).sum())
    fp = int((~ref_true & ref_pred).sum())
    sens = tp / (tp + fn) if tp + fn else float("nan")
    spec = tn / (tn + fp) if tn + fp else float("nan")
 
    cm = confusion_matrix(y_true, y_pred, labels=range(NUM_CLASSES))
    report = classification_report(
        y_true, y_pred, labels=range(NUM_CLASSES), target_names=CLASS_NAMES,
        output_dict=True, zero_division=0,
    )
    print(f"\n=== {split} ===")
    print(f"accuracy={acc:.4f}  quadratic-weighted kappa={qwk:.4f}")
    print(f"referable DR (grade>=2): sensitivity={sens:.4f}  specificity={spec:.4f}")
    print("confusion matrix (rows=true, cols=pred):\n", cm)
    print(classification_report(y_true, y_pred, labels=range(NUM_CLASSES),
                                target_names=CLASS_NAMES, zero_division=0))
    metrics = {
        "accuracy": acc, "qwk": qwk,
        "referable_sensitivity": sens, "referable_specificity": spec,
        "confusion_matrix": cm.tolist(), "per_class": report,
    }
    (out_dir / f"metrics_{split}.json").write_text(json.dumps(metrics, indent=2))
    return metrics
 
 
def export_tflite(model, out_path: Path):
    converter = tf.lite.TFLiteConverter.from_keras_model(model)
    converter.optimizations = [tf.lite.Optimize.DEFAULT]  # dynamic-range quantization
    out_path.write_bytes(converter.convert())
    print(f"TFLite model saved: {out_path} ({out_path.stat().st_size / 1e6:.1f} MB)")
 
 
# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True, help="CSV with id_code, diagnosis (0-4)")
    ap.add_argument("--img-dir", required=True)
    ap.add_argument("--out-dir", default="outputs")
    ap.add_argument(
        "--backbone",
        choices=["mobilenetv2", "mobilenetv3small", "nasnetmobile", "efficientnetb0"],
        default="mobilenetv2",
        help="CNN architecture; each is trained and exported independently",
    )
    ap.add_argument("--weights", default="imagenet",
                    help="'imagenet' (transfer learning, recommended) or 'none' (random init)")
    ap.add_argument("--img-size", type=int, default=224)
    ap.add_argument("--batch-size", type=int, default=32)
    ap.add_argument("--epochs-head", type=int, default=5, help="stage 1: backbone frozen")
    ap.add_argument("--epochs-finetune", type=int, default=20, help="stage 2: backbone unfrozen")
    ap.add_argument("--lr-head", type=float, default=1e-3)
    ap.add_argument("--lr-finetune", type=float, default=1e-4)
    ap.add_argument("--ben-graham", action="store_true", help="apply Ben Graham enhancement")
    ap.add_argument("--no-class-weights", action="store_true")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
 
    tf.keras.utils.set_random_seed(args.seed)
    out_dir = Path(args.out_dir) / args.backbone
    out_dir.mkdir(parents=True, exist_ok=True)
    weights = None if args.weights.lower() == "none" else args.weights
 
    # ---- data: stratified 70/15/15 split ---------------------------------- #
    df = resolve_paths(pd.read_csv(args.csv), Path(args.img_dir))
    df["diagnosis"] = df["diagnosis"].astype(int)
    print("Class distribution:\n", df["diagnosis"].value_counts().sort_index())
    train_df, tmp = train_test_split(df, test_size=0.30, stratify=df["diagnosis"], random_state=args.seed)
    val_df, test_df = train_test_split(tmp, test_size=0.50, stratify=tmp["diagnosis"], random_state=args.seed)
    print(f"train={len(train_df)} val={len(val_df)} test={len(test_df)}")
 
    aug = build_augmenter()
    mk = lambda d, training: make_dataset(
        d["path"].values, d["diagnosis"].values, args.img_size, args.batch_size,
        args.ben_graham, training, aug if training else None,
    )
    train_ds, val_ds, test_ds = mk(train_df, True), mk(val_df, False), mk(test_df, False)
 
    class_weight = None
    if not args.no_class_weights:
        cw = compute_class_weight("balanced", classes=np.arange(NUM_CLASSES), y=train_df["diagnosis"].values)
        class_weight = {i: float(w) for i, w in enumerate(cw)}
        print("class weights:", class_weight)
 
    # ---- model ------------------------------------------------------------ #
    model, base = build_model(args.backbone, args.img_size, weights)
    model.summary()
 
    ckpt = str(out_dir / "best.keras")
    callbacks = [
        tf.keras.callbacks.ModelCheckpoint(ckpt, monitor="val_loss", save_best_only=True),
        tf.keras.callbacks.EarlyStopping(monitor="val_loss", patience=6, restore_best_weights=True),
        tf.keras.callbacks.ReduceLROnPlateau(monitor="val_loss", factor=0.3, patience=2, min_lr=1e-7),
        tf.keras.callbacks.CSVLogger(str(out_dir / "training_log.csv"), append=True),
    ]
 
    def compile_model(lr):
        model.compile(
            optimizer=tf.keras.optimizers.Adam(lr),
            loss="sparse_categorical_crossentropy",
            metrics=["accuracy"],
        )
 
    # Stage 1: train the classification head with the backbone frozen.
    if args.epochs_head > 0 and weights is not None:
        base.trainable = False
        compile_model(args.lr_head)
        print("\n--- Stage 1: training classification layers (backbone frozen) ---")
        model.fit(train_ds, validation_data=val_ds, epochs=args.epochs_head,
                  class_weight=class_weight, callbacks=callbacks)
 
    # Stage 2: fine-tune everything (BatchNorm layers stay frozen for stability).
    base.trainable = True
    for l in base.layers:
        if isinstance(l, layers.BatchNormalization):
            l.trainable = False
    compile_model(args.lr_finetune if weights is not None else args.lr_head)
    print("\n--- Stage 2: fine-tuning ---")
    model.fit(train_ds, validation_data=val_ds, epochs=args.epochs_finetune,
              class_weight=class_weight, callbacks=callbacks)
 
    # ---- evaluate + export ------------------------------------------------ #
    evaluate(model, val_ds, val_df["diagnosis"].values, out_dir, "val")
    evaluate(model, test_ds, test_df["diagnosis"].values, out_dir, "test")
 
    model.save(out_dir / "model.keras")
    export_tflite(model, out_dir / "model.tflite")
    (out_dir / "config.json").write_text(json.dumps({
        "backbone": args.backbone, "img_size": args.img_size,
        "ben_graham": args.ben_graham, "class_names": CLASS_NAMES,
    }, indent=2))
    print(f"\nDone. Artifacts in {out_dir}/")
 
 
if __name__ == "__main__":
    main()
 
