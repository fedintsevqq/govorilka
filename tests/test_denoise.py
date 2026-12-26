"""Шумоподавление (волна 1): DSP-ядро — потоковый спектральный гейт на numpy."""

import numpy as np
import pytest

from govorilka.denoise import NoiseSuppressor


def _rms(samples):
    return float(np.sqrt(np.mean(np.square(np.asarray(samples, dtype=np.float64))))) if len(samples) else 0.0


def _run(suppressor, samples, chunk=1600):
    out = []
    for start in range(0, len(samples), chunk):
        out.append(suppressor.process(samples[start:start + chunk]))
    return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)


def test_silence_stays_silence():
    suppressor = NoiseSuppressor()
    out = _run(suppressor, np.zeros(16000, dtype=np.float32))
    assert _rms(out) == 0.0


def test_stationary_noise_gets_quieter_after_warmup():
    # белый шум −20 дБ: первые кадры шумодав только «слушает», дальше фон должен заметно упасть
    rng = np.random.default_rng(7)
    noise = (0.1 * rng.standard_normal(16000 * 3)).astype(np.float32)
    suppressor = NoiseSuppressor()
    out = _run(suppressor, noise)
    tail_in, tail_out = noise[16000:], out[16000:]
    assert _rms(tail_out) < _rms(tail_in) * 0.5  # ≥ 6 дБ тише по энергии
    assert _rms(tail_out) > 0.0  # но не в полную тишину: пол усиления есть


def test_speech_like_tone_survives():
    # гармонический тон (подобие гласного) после шумовой преамбулы — как речь после паузы:
    # шумодав сначала «услышал» фон, тон почти не теряет амплитуду, шум поверх прибирается
    rng = np.random.default_rng(11)
    t = np.arange(16000 * 2) / 16000.0
    tone = 0.3 * np.sin(2 * np.pi * 200 * t) + 0.15 * np.sin(2 * np.pi * 400 * t) + 0.07 * np.sin(2 * np.pi * 600 * t)
    tone[:8000] = 0.0  # первые полсекунды — чистый фон, речь ещё не началась
    mixture = (tone + 0.08 * rng.standard_normal(len(t))).astype(np.float32)
    suppressor = NoiseSuppressor()
    out = _run(suppressor, mixture)
    assert _rms(out[8000:]) >= _rms(tone[8000:]) * 0.8
    assert _rms(out[8000:]) < _rms(mixture[8000:])  # шум поверх тона при этом убрался хоть немного


def test_output_length_matches_input_for_any_chunking():
    rng = np.random.default_rng(3)
    samples = (0.2 * rng.standard_normal(12345)).astype(np.float32)
    suppressor = NoiseSuppressor()
    pieces = [samples[:100], samples[100:101], samples[101:5000], samples[5000:]]
    out = np.concatenate([suppressor.process(p) for p in pieces])
    assert len(out) == len(samples)


def test_garbage_input_is_safe():
    suppressor = NoiseSuppressor()
    assert suppressor.process("мусор") == "мусор"
    assert suppressor.process(None) is None
    empty = suppressor.process(np.zeros(0, dtype=np.float32))
    assert len(empty) == 0
    ints = suppressor.process(np.arange(1600, dtype=np.int16))
    assert len(ints) == 1600  # целое на входе — не падаем, длина честная


def test_reset_clears_state():
    rng = np.random.default_rng(5)
    noise = (0.1 * rng.standard_normal(16000)).astype(np.float32)
    suppressor = NoiseSuppressor()
    _run(suppressor, noise)
    suppressor.reset()
    out = _run(suppressor, noise[:1600])
    assert len(out) == 1600  # после сброса ведёт себя как новый: длина и без падения


def test_broken_frame_params_fall_back_to_defaults():
    suppressor = NoiseSuppressor(frame="мусор", hop=None)  # type: ignore[arg-type]
    out = suppressor.process(np.zeros(1600, dtype=np.float32))
    assert len(out) == 1600
    with pytest.raises((TypeError, ValueError)):
        NoiseSuppressor(frame=7, hop=3)  # кадр меньше окна — честный отказ конструктора
