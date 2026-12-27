"""Pinned local Pocket 4.0.1 German Jürgen INT8 backbone bundle."""
from hashlib import sha256

MODEL_FILES = {
    "manifest.json": "500b5f2c9d877c248ee3283c1a74c53c15327a2666d8cb246561595deac79943",
    "assets/flow_lm_aux.npz": "19fe4b53f30b6c985985ff83a59dea51a09550696e5b415c77de2e7099fa2f22",
    "assets/juergen.safetensors": "65104a25b2aa797c50b2cee555cb75deb6abba10169168b95857227a054126d1",
    "assets/tokenizer.json": "2d77849811e3d1b6ae80e5b11b203f57e1847901104d8a0573b34f46f8dddb53",
    "int8_backbone/flow_lm_flow.onnx": "e56d4fcba595f7ca047eaef5c4e651e4006dbfd6d27f460ce63b07f52ebac046",
    "int8_backbone/flow_lm_main.onnx": "0573a0d2d1f71dcc9cc32c158c411dc461d07804da8dd1ee1c7665c5f64e76a1",
    "int8_backbone/mimi_decoder.onnx": "85940ec4d95b10337c8a28b8ea55f2a9219df01bf281105676ac03d8db44522b",
    "int8_backbone/text_conditioner.onnx": "4ea616c47f6e394b702cc48f322d6021bef35e7f35ff83014d345b71122b18c2",
}


def verify_models(directory):
    for name, expected in MODEL_FILES.items():
        path = directory / name
        if not path.is_file() or path.is_symlink():
            raise RuntimeError(f"Modell fehlt: {name}. Bitte das vollständige Add-on erneut installieren.")
        digest = sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise RuntimeError(f"Modell beschädigt: {name}. Bitte das Add-on erneut installieren.")
