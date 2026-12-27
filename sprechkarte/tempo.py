"""Pitch-preserving tempo adjustment. Always process the original PCM."""
def arguments(source, target, rate):
    if not 0.5 <= rate <= 2:
        raise ValueError(rate)
    return ["-nostdin", "-v", "error", "-y", "-i", str(source), "-af",
            f"atempo={rate:.2f}", "-c:a", "pcm_s16le", str(target)]
