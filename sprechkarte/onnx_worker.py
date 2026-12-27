"""Production Pocket TTS 4.0.1 German Standard ONNX worker (int8_backbone, Jürgen).

Zero PyTorch dependency: uses onnxruntime + numpy + tokenizers + safetensors.
Implements Sprechkarte's exact WAV stdin/stdout protocol, per-job .cancel files,
--notify-ready handshake, and bounded text-free timings.tsv logging.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import resource
import sys
import time
import wave
from pathlib import Path
from typing import Any, Callable, Iterator

# Enforce thread caps before importing numpy / onnxruntime / tokenizers.
os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ["OMP_NUM_THREADS"] = "2"
os.environ["OPENBLAS_NUM_THREADS"] = "2"
os.environ["MKL_NUM_THREADS"] = "2"
os.environ["VECLIB_MAXIMUM_THREADS"] = "2"

import numpy as np
import onnxruntime as ort
import safetensors
from tokenizers import Tokenizer

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from spelling import for_voice  # noqa: E402

DEFAULT_VARIANT = "int8_backbone"
DEFAULT_THREADS = 2
MAX_THREADS = 2
DEFAULT_SEED = 42
TIMINGS_ROTATE_BYTES = 65536

_TERMINAL_PUNCTUATION = ".!?\u2026"
_WEAK_PUNCTUATION = ",;:-\u2013\u2014"
_CLOSERS = "\"'\u201d\u2019)]\u00bb"


def resolve_models_dir(models_dir: Path | None = None) -> Path:
    """Locate onnx_models/ adjacent to this worker (with sys.prefix fallback)."""
    if models_dir is not None:
        return Path(models_dir)
    adjacent = ROOT / "onnx_models"
    if adjacent.is_dir():
        return adjacent
    managed = Path(sys.prefix).parent / "model-v1"
    if managed.is_dir():
        return managed
    prefix_dir = Path(sys.prefix) / "onnx_models"
    if prefix_dir.is_dir():
        return prefix_dir
    return adjacent


def _ensure_terminal_punctuation(text: str) -> str:
    core = text.rstrip(_CLOSERS + " ")
    closers = text[len(core) :].strip()
    if not core or core[-1] in _TERMINAL_PUNCTUATION:
        return text
    if core[-1] in _WEAK_PUNCTUATION:
        return core.rstrip(_WEAK_PUNCTUATION + " ") + "." + closers
    return text + "."


def _prepare_text_prompt(
    text: str,
    replace_characters: dict[str, str],
    remove_semicolons: bool,
    pad_short: bool,
    append_terminal_punctuation: bool = True,
    capitalize_first_letter: bool = True,
) -> tuple[str, int]:
    text = text.strip()
    if replace_characters:
        text = " ".join(text.translate(str.maketrans(replace_characters)).split())
        text = re.sub(r"([.!?\u2026])\s*[,;:]", r"\1", text)
    if not text:
        raise ValueError("Empty prompt")
    text = text.replace("\n", " ").replace("\r", " ").replace("  ", " ")
    if remove_semicolons:
        text = text.replace(";", ",")
    word_count = len(text.split())
    frames_after_eos_guess = 3 if word_count <= 4 else 1
    if capitalize_first_letter and not text[0].isupper():
        text = text[0].upper() + text[1:]
    if append_terminal_punctuation:
        text = _ensure_terminal_punctuation(text)
    if pad_short and len(text.split()) < 5:
        text = " " * 8 + text
    return text, frames_after_eos_guess


def _load_voice_kv(safetensors_path: Path, num_layers: int) -> tuple[list[np.ndarray], list[np.ndarray]]:
    ks: list[np.ndarray] = []
    vs: list[np.ndarray] = []
    with safetensors.safe_open(str(safetensors_path), framework="np") as f:
        for i in range(num_layers):
            cache = f.get_tensor(f"transformer.layers.{i}.self_attn/cache")
            offset = int(f.get_tensor(f"transformer.layers.{i}.self_attn/offset").reshape(-1)[0])
            k = np.ascontiguousarray(cache[0, :, :offset, :, :].transpose(0, 2, 1, 3), dtype=np.float32)
            v = np.ascontiguousarray(cache[1, :, :offset, :, :].transpose(0, 2, 1, 3), dtype=np.float32)
            k.setflags(write=False)
            v.setflags(write=False)
            ks.append(k)
            vs.append(v)
    return ks, vs


def _require_file(path: Path, label: str) -> Path:
    if not path.is_file():
        raise FileNotFoundError(f"Missing ONNX {label}: {path}")
    return path


class PocketTTS4OnnxEngine:
    def __init__(
        self,
        models_dir: Path | None = None,
        variant: str = DEFAULT_VARIANT,
        threads: int = DEFAULT_THREADS,
        seed: int = DEFAULT_SEED,
        enable_cpu_mem_arena: bool = True,
    ) -> None:
        self.models_dir = resolve_models_dir(models_dir)
        manifest_path = _require_file(self.models_dir / "manifest.json", "manifest")
        self.manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        cfg = self.manifest["model_config"]
        assets = self.manifest["assets"]
        variants = self.manifest["variants"]
        if variant not in variants:
            raise ValueError(f"Unknown ONNX variant {variant!r}; available: {sorted(variants)}")
        variant_dir = self.models_dir / variants[variant]["dir"]
        self.variant = variant
        self.threads = max(1, min(int(threads), MAX_THREADS))

        self.sample_rate = int(cfg["sample_rate"])
        self.frame_rate = float(cfg["frame_rate"])
        self.latent_dim = int(cfg["latent_dim"])
        self.num_layers = int(cfg["num_layers"])
        self.min_frames_before_eos = int(cfg["min_frames_before_eos"])
        self.fade_in_samples = int(cfg["fade_in_samples"])
        self.replace_characters: dict[str, str] = dict(cfg["replace_characters"])
        self.remove_semicolons = bool(cfg["remove_semicolons"])
        self.pad_short = bool(cfg["pad_with_spaces_for_short_inputs"])
        self.append_terminal_punctuation = bool(cfg["append_terminal_punctuation"])
        self.capitalize_first_letter = bool(cfg["capitalize_first_letter"])

        self.temperature = float(cfg["default_temperature"])
        self.lsd_steps = int(cfg["default_sampler_decode_steps"])
        self.eos_threshold = float(cfg["default_eos_threshold"])
        self.rng = np.random.default_rng(seed)

        tokenizer_path = _require_file(self.models_dir / assets["tokenizer"], "tokenizer")
        aux_path = _require_file(self.models_dir / assets["flow_lm_aux"], "flow_lm_aux")
        voice_path = _require_file(self.models_dir / assets["juergen_voice"], "juergen voice")

        tc_path = _require_file(variant_dir / "text_conditioner.onnx", "text_conditioner model")
        main_path = _require_file(variant_dir / "flow_lm_main.onnx", "flow_lm_main model")
        flow_path = _require_file(variant_dir / "flow_lm_flow.onnx", "flow_lm_flow model")
        mimi_path = _require_file(variant_dir / "mimi_decoder.onnx", "mimi_decoder model")

        self.tokenizer = Tokenizer.from_file(str(tokenizer_path))
        with np.load(aux_path) as aux:
            self.bos_emb = np.ascontiguousarray(aux["bos_emb"].reshape(1, 1, self.latent_dim), dtype=np.float32)
            self.input_linear_w_t = np.ascontiguousarray(aux["input_linear_weight"].T, dtype=np.float32)
        self.bos_emb.setflags(write=False)
        self.input_linear_w_t.setflags(write=False)

        self.base_ks, self.base_vs = _load_voice_kv(voice_path, self.num_layers)
        self.fade_in = np.linspace(0.0, 1.0, self.fade_in_samples, dtype=np.float32)
        self.fade_in.setflags(write=False)

        if hasattr(ort, "set_default_logger_severity"):
            ort.set_default_logger_severity(3)

        providers = ["CPUExecutionProvider"]

        def _make_opts(intra_threads: int) -> ort.SessionOptions:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = intra_threads
            opts.inter_op_num_threads = 1
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            opts.enable_cpu_mem_arena = enable_cpu_mem_arena
            opts.enable_mem_pattern = True
            opts.log_severity_level = 3
            opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
            return opts

        self.sess_tc = ort.InferenceSession(
            str(tc_path), sess_options=_make_opts(1), providers=providers
        )
        self.sess_main = ort.InferenceSession(
            str(main_path), sess_options=_make_opts(self.threads), providers=providers
        )
        self.sess_flow = ort.InferenceSession(
            str(flow_path), sess_options=_make_opts(self.threads), providers=providers
        )
        self.sess_mimi = ort.InferenceSession(
            str(mimi_path), sess_options=_make_opts(self.threads), providers=providers
        )

        dt = 1.0 / self.lsd_steps
        self._st_buffers: list[tuple[np.ndarray, np.ndarray]] = []
        for j in range(self.lsd_steps):
            s_arr = np.array([[j / self.lsd_steps]], dtype=np.float32)
            t_arr = np.array([[(j / self.lsd_steps) + dt]], dtype=np.float32)
            s_arr.setflags(write=False)
            t_arr.setflags(write=False)
            self._st_buffers.append((s_arr, t_arr))

    def phrases(self, text: str) -> Iterator[str]:
        words = text.split()
        if len(words) < 2 or len(self.tokenizer.encode(text).ids) <= 46:
            yield text
            return
        mid = len(words) // 2
        cut = min(
            range(1, len(words)),
            key=lambda i: abs(i - mid) - 2 * int(words[i - 1].endswith(",")),
        )
        yield from self.phrases(" ".join(words[:cut]))
        yield from self.phrases(" ".join(words[cut:]))

    def synthesize(
        self,
        text: str,
        *,
        cancel_check: Callable[[], bool] | None = None,
        max_frames_cap: int = 400,
    ) -> tuple[np.ndarray, bool]:
        def cancelled() -> bool:
            return cancel_check is not None and cancel_check()

        if cancelled():
            return np.zeros((0,), dtype=np.float32), True

        spoken_text = for_voice(text)
        all_audio: list[np.ndarray] = []
        dt = 1.0 / self.lsd_steps
        std = math.sqrt(self.temperature) if self.temperature > 0.0 else 0.0

        for phrase in self.phrases(spoken_text):
            if cancelled():
                return np.zeros((0,), dtype=np.float32), True
            if not phrase.strip():
                continue
            try:
                prompt, guess = _prepare_text_prompt(
                    phrase,
                    self.replace_characters,
                    self.remove_semicolons,
                    self.pad_short,
                    self.append_terminal_punctuation,
                    self.capitalize_first_letter,
                )
            except ValueError:
                continue

            frames_after_eos = guess + 2  # Matches Pocket TTS 4.0.1 generate_audio_stream
            token_ids = self.tokenizer.encode(prompt).ids
            if not token_ids:
                continue

            if cancelled():
                return np.zeros((0,), dtype=np.float32), True

            text_emb = self.sess_tc.run(
                None, {"token_ids": np.array([token_ids], dtype=np.int64)}
            )[0]

            if cancelled():
                return np.zeros((0,), dtype=np.float32), True

            # Text conditioning pass starting from immutable Jürgen KV cache.
            feed: dict[str, np.ndarray] = {"inputs_embeds": text_emb}
            for i in range(self.num_layers):
                feed[f"past_k_{i}"] = self.base_ks[i]
                feed[f"past_v_{i}"] = self.base_vs[i]
            res = self.sess_main.run(None, feed)
            ks = [res[2 + 2 * i] for i in range(self.num_layers)]
            vs = [res[2 + 2 * i + 1] for i in range(self.num_layers)]

            # Matches TTSModel._estimate_max_gen_len: tokens / 3.0 + 2.0 sec
            est_sec = len(token_ids) / 3.0 + 2.0
            frame_limit = min(max_frames_cap, max(25, math.ceil(est_sec * self.frame_rate)))

            curr = self.bos_emb
            eos_step: int | None = None
            latents: list[np.ndarray] = []

            for step in range(frame_limit):
                if cancelled():
                    return np.zeros((0,), dtype=np.float32), True

                emb_step = np.matmul(curr, self.input_linear_w_t)
                feed = {"inputs_embeds": emb_step}
                for i in range(self.num_layers):
                    feed[f"past_k_{i}"] = ks[i]
                    feed[f"past_v_{i}"] = vs[i]
                res = self.sess_main.run(None, feed)
                conditioning = res[0]
                eos_logit = float(res[1][0, 0])
                ks = [res[2 + 2 * i] for i in range(self.num_layers)]
                vs = [res[2 + 2 * i + 1] for i in range(self.num_layers)]

                if (
                    eos_logit > self.eos_threshold
                    and eos_step is None
                    and step >= self.min_frames_before_eos
                ):
                    eos_step = step
                if eos_step is not None and step >= eos_step + frames_after_eos:
                    break

                if cancelled():
                    return np.zeros((0,), dtype=np.float32), True

                if std > 0.0:
                    x = self.rng.normal(0.0, std, (1, self.latent_dim)).astype(np.float32)
                else:
                    x = np.zeros((1, self.latent_dim), dtype=np.float32)

                for s_arr, t_arr in self._st_buffers:
                    if cancelled():
                        return np.zeros((0,), dtype=np.float32), True
                    flow = self.sess_flow.run(
                        None, {"c": conditioning, "s": s_arr, "t": t_arr, "x": x}
                    )[0]
                    x = x + flow * dt

                latent = x.reshape(1, 1, self.latent_dim)
                latents.append(latent)
                curr = latent

            # Drop KV cache references promptly before Mimi decoding.
            ks.clear()
            vs.clear()
            feed.clear()

            if cancelled():
                return np.zeros((0,), dtype=np.float32), True

            if latents:
                all_lat = np.concatenate(latents, axis=1)
                latents.clear()
                wav = self.sess_mimi.run(None, {"latent": all_lat})[0].reshape(-1).copy()
                del all_lat
                if cancelled():
                    return np.zeros((0,), dtype=np.float32), True
                n = min(self.fade_in_samples, len(wav))
                if n > 0:
                    wav[:n] *= self.fade_in[:n]
                all_audio.append(wav)

        if not all_audio:
            return np.zeros((0,), dtype=np.float32), False
        audio = np.concatenate(all_audio) if len(all_audio) > 1 else all_audio[0]
        if not np.all(np.isfinite(audio)):
            raise RuntimeError("Non-finite audio generated")
        return audio, False


def _record_timing(
    out_dir: Path,
    number: Any,
    started: float,
    cpu: float,
    cancelled: bool,
) -> None:
    """Keep a bounded, text-free record of the latest jobs for local diagnosis."""
    try:
        stats = out_dir / "timings.tsv"
        if stats.exists() and stats.stat().st_size > TIMINGS_ROTATE_BYTES:
            stats.replace(stats.with_suffix(".previous"))
        with stats.open("a", encoding="utf-8") as log:
            print(
                number,
                round(time.monotonic() - started, 3),
                round(time.process_time() - cpu, 3),
                resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                int(cancelled),
                sep="\t",
                file=log,
            )
    except OSError:
        pass


def main(argv: list[str] | None = None, *, variant: str = DEFAULT_VARIANT) -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Sprechkarte Pocket TTS 4.0.1 ONNX worker")
    parser.add_argument("out_dir", type=Path)
    parser.add_argument("--notify-ready", action="store_true")
    parser.add_argument("--models-dir", type=Path, default=None)
    parser.add_argument("--variant", default=variant)
    parser.add_argument("--threads", type=int, default=DEFAULT_THREADS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args(argv)

    engine = PocketTTS4OnnxEngine(
        models_dir=args.models_dir,
        variant=args.variant,
        threads=args.threads,
        seed=args.seed,
    )

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.notify_ready:
        print("ready", flush=True)

    for line in sys.stdin:
        if not line.strip():
            continue
        number: Any = -1
        target: Path | None = None
        cancelled = False
        started, cpu = time.monotonic(), time.process_time()
        try:
            number, text = json.loads(line)
            if not isinstance(text, str):
                text = str(text)
            target = out_dir / f"{int(number)}.wav"
            cancel = target.with_suffix(".cancel")
            if cancel.exists():
                cancelled = True
                target.unlink(missing_ok=True)
                print("empty", flush=True)
                continue
            if not any(ch.isalnum() for ch in text):
                print("empty", flush=True)
                continue
            audio, cancelled = engine.synthesize(text, cancel_check=cancel.exists)
            if cancelled or len(audio) == 0:
                target.unlink(missing_ok=True)
                print("empty", flush=True)
                continue
            pcm16 = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2")
            with wave.open(str(target), "wb") as wf:
                wf.setparams((1, 2, engine.sample_rate, 0, "NONE", ""))
                wf.writeframes(pcm16.tobytes())
            if cancel.exists():
                cancelled = True
                target.unlink(missing_ok=True)
                print("empty", flush=True)
                continue
            print("ok" if len(pcm16) else "empty", flush=True)
        except Exception as exc:
            if target is not None:
                target.unlink(missing_ok=True)
            print("error " + str(exc).replace("\n", " "), flush=True)
        finally:
            _record_timing(out_dir, number, started, cpu, cancelled)

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (KeyboardInterrupt, BrokenPipeError):
        raise SystemExit(0)
