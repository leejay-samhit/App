"""Before/after measurements for the image library (run manually):
    python tests/perf_iter143.py
Uses temp collections `perf_i143_*` only; empties them afterwards."""
import asyncio
import io
import os
import random
import statistics
import sys
import time
import tracemalloc

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dotenv import dotenv_values  # noqa: E402
ENV = dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env"))
for k, v in ENV.items():
    os.environ.setdefault(k, v or "")
import pymongo  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

M = pymongo.MongoClient(ENV["MONGO_URL"])[ENV["DB_NAME"]]


def timed(fn, n=300):
    t = []
    for i in range(n):
        s = time.perf_counter(); fn(i); t.append((time.perf_counter() - s) * 1000)
    return round(statistics.median(t), 3), round(sorted(t)[int(n * 0.95)], 3)


def url_lookup():
    c = M.perf_i143_assets
    c.delete_many({})
    c.insert_many([{"source_url": f"https://cdn.example.com/p/{i}.jpg?v=1", "ref": f"/api/img/{i:040x}.jpg", "ok": True}
                   for i in range(60000)])
    before = timed(lambda i: c.find_one({"source_url": f"https://cdn.example.com/p/{(i * 97) % 60000}.jpg?v=1"}))
    c.create_index("source_url", unique=True)
    after = timed(lambda i: c.find_one({"source_url": f"https://cdn.example.com/p/{(i * 97) % 60000}.jpg?v=1"}))
    c.delete_many({})
    return before, after


def ref_count():
    c = M.perf_i143_products
    c.delete_many({})
    c.insert_many([{"id": f"p{i}", "vendor_id": f"v{i % 300}", "image_url": f"/api/img/{i % 5000:040x}.jpg",
                    "images": [f"/api/img/{i % 5000:040x}.jpg", f"/api/img/{(i + 1) % 5000:040x}.jpg"]} for i in range(60000)])
    q = lambda i: c.count_documents({"$or": [{"image_url": f"/api/img/{i % 5000:040x}.jpg"}, {"images": f"/api/img/{i % 5000:040x}.jpg"}]})
    before = timed(q, 60)
    c.create_index([("image_url", "hashed")]); c.create_index("images")
    after = timed(q, 300)
    c.delete_many({})
    return before, after


def import_10k(module=None):
    """10,000 products, 400 distinct photo links repeated across them —
    the real pipeline with the network replaced by generated photos."""
    from core import image_store as _cur
    image_store = module or _cur
    pics = {}

    def pic(seed):
        r = random.Random(seed); im = Image.new("RGB", (1600, 1200), (r.randint(0, 255),) * 3); d = ImageDraw.Draw(im)
        for _ in range(30):
            x, y = r.randint(0, 1500), r.randint(0, 1100); d.rectangle([x, y, x + 200, y + 150], fill=(r.randint(0, 255), 0, r.randint(0, 255)))
        b = io.BytesIO(); im.save(b, format="JPEG", quality=95); return b.getvalue()
    calls = {"n": 0}

    async def fake(url):
        calls["n"] += 1
        seed = int(url.rsplit("/", 1)[1].split(".")[0])
        if seed not in pics:
            pics[seed] = pic(seed)
        await asyncio.sleep(0.05)       # simulated CDN latency
        return pics[seed], ""
    image_store._download = fake
    tag = f"perf{int(time.time())}"
    urls = [f"https://cdn.perf-i143.example/{tag}/{i}.jpg" for i in range(400)]

    async def go():
        sem = asyncio.Semaphore(16)

        async def one(i):
            async with sem:
                p = {"image_url": urls[i % 400], "images": [urls[i % 400], urls[(i * 7) % 400]]}
                return await image_store.persist_product_images(p)
        tracemalloc.start() if TRACE else None
        s = time.perf_counter()
        res = await asyncio.gather(*[one(i) for i in range(10000)])
        dur = time.perf_counter() - s
        peak = (tracemalloc.get_traced_memory()[1] / 1024 / 1024) if TRACE else 0
        tracemalloc.stop() if TRACE else None
        return res, dur, peak
    cpu0 = time.process_time()
    res, dur, peak = asyncio.new_event_loop().run_until_complete(go())
    cpu = time.process_time() - cpu0
    keys = {r.split("/")[-1] for p in res for r in []}
    if module is not None:
        rows = list(M.image_assets.find({"source_url": {"$regex": f"^https://cdn.perf-i143.example/{tag}/"}}, {"ref": 1}))
        M.product_image_files.delete_many({"_id": {"$in": [r["ref"].split("/")[-1] for r in rows if r.get("ref")]}})
        M.image_assets.delete_many({"source_url": {"$regex": f"^https://cdn.perf-i143.example/{tag}/"}})
        return {"seconds": round(dur, 1), "cpu_seconds": round(cpu, 1), "downloads": calls["n"]}
    lib_rows = M.image_library.count_documents({"first_source_url": {"$regex": f"^https://cdn.perf-i143.example/{tag}/"}})
    out = {"products": 10000, "photo_links": 20000, "distinct_links": 400, "downloads": calls["n"],
           "library_rows": lib_rows, "seconds": round(dur, 1), "cpu_seconds": round(cpu, 1), "peak_python_mb": round(peak, 1)}
    # clean the perf rows
    rows = list(M.image_library.find({"first_source_url": {"$regex": f"^https://cdn.perf-i143.example/{tag}/"}}, {"key": 1, "id": 1}))
    ks = [r["key"] for r in rows]; ids = [r["id"] for r in rows]
    M.product_image_files.delete_many({"_id": {"$in": ks}})
    M.image_library.delete_many({"key": {"$in": ks}})
    M.image_originals.delete_many({"image_id": {"$in": ids}})
    M.image_audit.delete_many({"image_id": {"$in": ids}})
    M.image_assets.delete_many({"source_url": {"$regex": f"^https://cdn.perf-i143.example/{tag}/"}})
    return out


TRACE = "--mem" in sys.argv

if __name__ == "__main__":
    if "--old" in sys.argv:
        import importlib.util
        spec = importlib.util.spec_from_file_location("old_image_store", "/tmp/old_image_store.py")
        old = importlib.util.module_from_spec(spec); spec.loader.exec_module(old)
        print("10k import OLD pipeline:", import_10k(old)); sys.exit()
    print("URL lookup ms (median, p95) before/after index:", url_lookup())
    print("Reference count ms before/after index:", ref_count())
    print("10k import:", import_10k())
