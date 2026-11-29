"""Seed look-alike photos for UI testing of Admin → Image library (dev only).
    python tests/ui_seed_iter143.py        → prints the seeded ids
Rows are tagged ui-i143-*; remove with --clean."""
import asyncio
import io
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dotenv import dotenv_values  # noqa: E402
ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
import pymongo  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
from core import image_store  # noqa: E402

M = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]
CONTENT = {}


async def fake(url):
    return CONTENT[url], ""
image_store._download = fake


def pic(seed, size=(900, 900), q=92):
    r = random.Random(seed); im = Image.new("RGB", size, (240, 240, 240)); d = ImageDraw.Draw(im)
    for _ in range(25):
        x, y = r.randint(0, size[0]), r.randint(0, size[1])
        d.ellipse([x, y, x + r.randint(60, 300), y + r.randint(60, 300)], fill=(r.randint(0, 255), r.randint(0, 255), r.randint(0, 255)))
    b = io.BytesIO(); im.save(b, format="JPEG", quality=q); return b.getvalue()


def lookalike(raw):
    im = Image.open(io.BytesIO(raw)).resize((600, 600)); b = io.BytesIO(); im.save(b, format="JPEG", quality=50); return b.getvalue()


async def main():
    out = []
    for i in range(3):
        seed = random.randint(1, 10**9)
        a = f"https://cdn.ui-i143.example/{seed}/original.jpg"; b = f"https://cdn.ui-i143.example/{seed}/copy.jpg"
        CONTENT[a] = pic(seed); CONTENT[b] = lookalike(CONTENT[a])
        ra, _ = await image_store.persist_external_image(a)
        rb, _ = await image_store.persist_external_image(b)
        for j, ref in enumerate((ra, rb)):
            M.products.insert_one({"id": f"ui-i143-{seed}-{j}", "name": f"UI Test Tea {i + 1}", "category": "Beverages",
                                   "vendor_id": f"ui-i143-vendor-{j}", "price": 99, "stock": 5, "image_url": ref, "images": [ref]})
        out.append((M.image_library.find_one({"ref": ra})["id"], M.image_library.find_one({"ref": rb})["id"]))
    print("approved / pending pairs:", out)


def clean():
    ids = [p["image_url"] for p in M.products.find({"id": {"$regex": "^ui-i143-"}}, {"image_url": 1})]
    keys = [r.split("/")[-1] for r in ids if r]
    M.products.delete_many({"id": {"$regex": "^ui-i143-"}})
    M.image_library.delete_many({"key": {"$in": keys}})
    M.product_image_files.delete_many({"_id": {"$in": keys}})
    M.image_assets.delete_many({"source_url": {"$regex": "^https://cdn.ui-i143.example/"}})
    M.product_image_flags.delete_many({"product_id": {"$regex": "^ui-i143-"}})


if __name__ == "__main__":
    clean() if "--clean" in sys.argv else asyncio.run(main())
