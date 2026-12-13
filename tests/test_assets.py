"""python tests/test_assets.py (or pytest): folder expansion for upload_assets / studio_import."""
import os
import tempfile

from mcp_tools import assets
from mcp_tools.assets import TYPES, expand


def test_expand():
    d = tempfile.mkdtemp()
    for n in ["m.fbx", "tex.png", "notes.txt", "song.mp3"]:
        open(os.path.join(d, n), "w").close()
    names = lambda fs: [os.path.basename(f) for f in fs]
    assert names(expand([d], set(TYPES))) == ["m.fbx", "song.mp3"]  # a mesh's textures stay out
    assert names(expand([os.path.join(d, "tex.png")], set(TYPES))) == ["tex.png"]  # unless named
    os.remove(os.path.join(d, "m.fbx"))
    assert names(expand([d, d], set(TYPES))) == ["song.mp3", "tex.png"]
    for bad in ["nope.png", "notes.txt"]:
        try:
            expand([os.path.join(d, bad)], set(TYPES))
            raise AssertionError(f"{bad} should fail")
        except ValueError:
            pass


def test_model_luau():
    """Every uploaded model comes back with Luau that inserts it; other assets don't. No network."""
    fake = lambda name, data, ctype, kind, key, who: {"assetId": "42", "assetType": kind,
                                                      "name": name, "moderation": "approved"}
    real, assets.upload = assets.upload, fake
    try:
        todo = {"C:/x/car.fbx": [("car", b"", "model/fbx", "Model")],
                "C:/x/song.mp3": [("song", b"", "audio/mpeg", "Audio")],
                "C:/x/big.obj": [("big_1", b"", "", "Model"), ("big_2", b"", "", "Model")]}
        out = assets.upload_many({"todo": todo, "key": "", "creator": {}})
    finally:
        assets.upload = real
    car = out["C:/x/car.fbx"]["luau"]
    assert "{42}" in car and '"car"' in car and "GetChildren() do d.Parent = model" in car
    assert "luau" not in out["C:/x/song.mp3"]
    assert 'IsA("BasePart")' in out["C:/x/big.obj"]["luau"]


if __name__ == "__main__":
    test_expand()
    test_model_luau()
    print("ok")
