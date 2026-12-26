"""Шумоподавление перед распознаванием (волна 1): потоковый спектральный гейт на numpy.

Место в конвейере — хук prepare источника (там же эхоподавление): чистим звук до нарезки
на фразы и распознавания, видео и эталон для AEC не трогаем. Алгоритм консервативный,
в духе noisereduce: кадр 512/хоп 256 при 16 кГц, оценка шума — минимум сглаженного PSD по
бинам (быстрый спуск к тишине, медленный подъём ~3 c), усиление Винера с полом −20 дБ и
сглаживанием по частоте. Бины речи (высокий SNR) получают усиление около единицы —
речь не «съедаем», давим только то, что похоже на фон.

Поток обрабатывается кусками любой длины; выход той же длины, что вход, с задержкой
в один кадр (первые 32 мс — тишинаpriming). Хвост короче кадра при остановке может
не дойти до распознавания (≤32 мс) — как у эхоподавления, сегментер это переживёт.
Состояние своё у каждого источника: микрофон и звук компьютера шумят по-разному.
"""

from __future__ import annotations

import logging

import numpy as np

log = logging.getLogger(__name__)

DEFAULT_FRAME = 512  # 32 мс при 16 кГц
DEFAULT_HOP = 256  # 50% перекрытие — стандартное для OLA с окном Ханна
GAIN_FLOOR = 0.08  # −22 дБ: ниже не давим, чтобы речь не рассыпалась в «музыкальный» шум
OVERSUBTRACT = 3.0  # оценка шума всё равно чуть ниже среднего psd фона — компенсируем вычитание
NOISE_RISE = 0.01  # шум поднимается только в шумоподобных бинах (psd < 2·оценка): речь оценку не тянет вверх
NOISE_FALL = 0.2  # спуск к тишине: быстро (5 кадров), но без прыжка на случайный минимум


class NoiseSuppressor:
    """Потоковый шумодав: process(samples) -> samples той же длины (float32, моно)."""

    def __init__(self, frame: object = DEFAULT_FRAME, hop: object = DEFAULT_HOP) -> None:
        frame = frame if isinstance(frame, int) and not isinstance(frame, bool) else DEFAULT_FRAME
        hop = hop if isinstance(hop, int) and not isinstance(hop, bool) else DEFAULT_HOP
        if frame < 16 or hop < 1 or hop > frame // 2:  # кадр вырожден — честный отказ сразу, а не тихий мусор
            raise ValueError("Неверные параметры кадра шумоподавления")
        self._frame, self._hop = frame, hop
        # периодическое окно Ханна: сумма квадратов при 50% перекрытии постоянна (WOLA)
        self._window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(frame) / frame)).astype(np.float32)
        self._window_sq = (self._window ** 2).astype(np.float32)
        self.reset()

    def reset(self) -> None:
        """Сброс состояния: оценка шума и буферы — как у нового (очередной фон услышим заново)."""
        self._tail = np.zeros(0, dtype=np.float32)  # недочитанный хвост входа (< кадра)
        self._ola = np.zeros(0, dtype=np.float32)  # синтез: неэмиттированный хвост
        self._wsum = np.zeros(0, dtype=np.float32)  # сумма квадратов окна там же
        self._queue = np.zeros(self._frame, dtype=np.float32)  # очередь выхода, примагничена тишиной на кадр
        self._noise: np.ndarray | None = None  # оценка PSD шума по бинам
        self._psd_smooth: np.ndarray | None = None

    def process(self, samples: object) -> object:
        """Чистит кусок звука; длина выхода равна входу. Не-массив/не-моно — вернуть как есть."""
        if not isinstance(samples, np.ndarray) or samples.ndim != 1:
            return samples  # не наш формат: конвейер решит сам, поток не рвём
        flat = samples.astype(np.float32, copy=False)
        if flat.size == 0:
            return np.zeros(0, dtype=np.float32)
        data = np.concatenate([self._tail, flat]) if self._tail.size else flat
        emitted: list[np.ndarray] = []
        pos = 0
        while pos + self._frame <= data.size:
            emitted.append(self._accumulate(self._filter_frame(data[pos:pos + self._frame])))
            pos += self._hop
        self._tail = data[pos:].copy()
        if emitted:
            self._queue = np.concatenate([self._queue, *emitted])
        if self._queue.size < flat.size:  # страховка: очередь обязана покрывать вход (прим — кадр тишины)
            self._queue = np.concatenate([self._queue, np.zeros(flat.size - self._queue.size, dtype=np.float32)])
        out = self._queue[:flat.size].copy()
        self._queue = self._queue[flat.size:]
        return out

    def _filter_frame(self, piece: np.ndarray) -> np.ndarray:
        """Один кадр через спектральный гейт: анализ → усиление → синтез (окно с обеих сторон)."""
        spectrum = np.fft.rfft(piece * self._window)
        psd = (spectrum.real ** 2 + spectrum.imag ** 2).astype(np.float64)
        if self._psd_smooth is None or self._noise is None:
            self._psd_smooth = psd.copy()
            self._noise = psd.copy()  # первый кадр — вся правда о фоне; дальше минимум уточнит
        else:
            self._psd_smooth = 0.5 * psd + 0.5 * self._psd_smooth
            # оценка шума: быстрый спуск, когда psd просел ниже оценки; подъём — только где psd того же
            # порядка, что и оценка (фон), speech-бины (psd ≫ оценка) заморожены и вверх не ползут.
            # Чистый минимум занижает шум в разы — спуск скоростью, а не прыжком (OVERSUBTRACT добивает остаток).
            rising = (self._psd_smooth >= self._noise) & (self._psd_smooth < 2.0 * np.maximum(self._noise, 1e-12))
            self._noise = np.where(self._psd_smooth < self._noise,
                                   self._noise + NOISE_FALL * (self._psd_smooth - self._noise),
                                   np.where(rising, self._noise + NOISE_RISE * (self._psd_smooth - self._noise), self._noise))
        gain = np.clip(1.0 - OVERSUBTRACT * self._noise / np.maximum(self._psd_smooth, 1e-12), GAIN_FLOOR, 1.0)
        padded = np.concatenate(([gain[0]], gain, [gain[-1]]))  # сглаживание по частоте — от «музыки» бинов
        gain = 0.25 * (padded[:-2] + 2.0 * padded[1:-1] + padded[2:])
        return (np.fft.irfft(spectrum * gain, n=self._frame).astype(np.float32)) * self._window

    def _accumulate(self, filtered: np.ndarray) -> np.ndarray:
        """Накладывает кадр в синтез и возвращает финальные hop сэмплов (голова буфера всегда перед кадром)."""
        if self._ola.size < self._frame:
            pad = self._frame - self._ola.size
            self._ola = np.concatenate([self._ola, np.zeros(pad, dtype=np.float32)])
            self._wsum = np.concatenate([self._wsum, np.zeros(pad, dtype=np.float32)])
        self._ola[:self._frame] += filtered
        self._wsum[:self._frame] += self._window_sq
        head, head_sum = self._ola[:self._hop], self._wsum[:self._hop]
        out = np.where(head_sum > 1e-8, head / np.maximum(head_sum, 1e-8), 0.0).astype(np.float32)
        self._ola = self._ola[self._hop:]
        self._wsum = self._wsum[self._hop:]
        return out
