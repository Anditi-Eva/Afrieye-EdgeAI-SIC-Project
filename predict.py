"""Predict DR grade for one fundus image.
 
  python predict.py --model outputs/mobilenetv3small/model.keras \
      --config outputs/mobilenetv3small/config.json --image eye.png
"""
import argparse
import json
 
import numpy as np
import tensorflow as tf
 
from train import load_image
 
 
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="outputs/model.keras")
    ap.add_argument("--config", default="outputs/config.json")
    ap.add_argument("--image", required=True)
    args = ap.parse_args()
 
    cfg = json.load(open(args.config))
    model = tf.keras.models.load_model(args.model)
    img = load_image(args.image, cfg["img_size"], cfg["ben_graham"]).numpy()
    probs = model.predict(img[None], verbose=0)[0]
 
    grade = int(np.argmax(probs))
    print(f"Predicted: {cfg['class_names'][grade]} (grade {grade}, p={probs[grade]:.2f})")
    for name, p in zip(cfg["class_names"], probs):
        print(f"  {name:<18} {p:.3f}")
    print("Referable DR (moderate or worse):", "YES - refer" if grade >= 2 else "no")
 
 
if __name__ == "__main__":
    main()
 
