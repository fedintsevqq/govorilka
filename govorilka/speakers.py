"""Различение собеседников по голосу.

Для каждой фразы считаем «отпечаток» голоса (wespeaker, 256 чисел) и сравниваем
с уже известными голосами. Похож — тот же человек, нет — новый собеседник.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from itertools import count

import numpy as np

from govorilka import models
from govorilka.config import SAMPLE_RATE

SAME_SPEAKER = 0.5  # косинусная близость: свой голос 0.6–0.9, чужой 0.3–0.45
REGROUP_ALWAYS_UNTIL = 48  # первые фразы группируем сразу: голосов мало, и ошибка дороже экономии
REGROUP_EVERY = 16  # дальше пересчёт всех кластеров — не чаще одной длинной фразы из шестнадцати (аудит A-05)
MIN_EMBED_S = 1.0  # фраза короче — отпечаток ненадёжен: в кластеры голосов не входит
MIN_SHORT_S = 0.6  # «да», «угу» короче этого вовсе не сравниваем: отпечаток из шума
SHORT_SAME = 0.50  # короткая фраза относится к голосу, если похожа на него хотя бы так (иначе — тот же, что был)
MAX_SPEAKERS = 12


def _usable_vector(vector: np.ndarray) -> bool:
    """Отпечаток, на котором не падает scipy: конечный, ненулевой и плоский (не матрица).

    Ненулевость проверяем по самому большому элементу, а не по норме: норма отпечатка с огромными
    элементами переполняется в inf, и такой отпечаток раньше ронял кластеризацию целиком."""
    arr = np.asarray(vector, dtype=np.float64)
    return bool(arr.ndim == 1 and arr.size and np.isfinite(arr).all() and np.max(np.abs(arr)) > 0)


def _unit(vector: np.ndarray) -> np.ndarray:
    """Отпечаток единичной длины: сначала делим на самый большой элемент, поэтому не переполняемся."""
    try:
        arr = np.asarray(vector, dtype=np.float64).reshape(-1)
    except (TypeError, ValueError):  # строка вместо отпечатка — пустой вектор, а не английский ValueError
        return np.zeros(0, dtype=np.float64)
    scale = float(np.max(np.abs(arr))) if arr.size else 0.0
    if not np.isfinite(scale) or scale == 0:
        return np.zeros(arr.shape, dtype=np.float64)
    scaled = arr / scale
    return scaled / (np.linalg.norm(scaled) or 1.0)


class SpeakerModel:
    """Модель отпечатков голоса (26 МБ). Одна на приложение."""

    def __init__(self, on_status: models.StatusCallback = lambda _: None) -> None:
        from onnx_asr.loader import Manager  # type: ignore[attr-defined]  # библиотека не помечает Manager экспортом
        from onnx_asr.model_specs import create_se_resolver

        models.ensure_downloaded("se", models.SPEAKER_REPO, "модель голосов", on_status)
        resolver = create_se_resolver(models.SPEAKER_REPO, local_dir=models.local_dir(models.SPEAKER_REPO))
        self._model = Manager(onnx_config={"providers": models.CPU}).create_se(resolver)
        self._lock = threading.Lock()

    def embed(self, audio: np.ndarray) -> np.ndarray:
        with self._lock:
            vector: np.ndarray = np.asarray(
                self._model.embedding(audio, sample_rate=SAMPLE_RATE),  # type: ignore[arg-type]
                dtype=np.float32,
            ).reshape(-1)
        norm = float(np.linalg.norm(vector))
        if not np.isfinite(norm) or norm == 0:
            return np.zeros_like(vector)  # битый отпечаток: Diarizer такой не кластеризует
        return np.asarray(vector / norm, dtype=np.float32)


@dataclass
class _Voice:
    total: np.ndarray
    count: int = 1

    @property
    def centroid(self) -> np.ndarray:
        return np.asarray(self.total / (np.linalg.norm(self.total) or 1.0), dtype=np.float32)


@dataclass(frozen=True)
class Sample:
    """Отпечаток одной фразы: по key (время начала фразы) находим реплику в транскрипте."""

    key: float
    vector: np.ndarray
    seconds: float
    label: int  # номер, выданный по ходу записи


@dataclass
class Diarizer:
    """Подписывает голоса по ходу записи: 1, 2, 3… и копит отпечатки для уточнения после созвона.

    Каждую новую фразу не сравнивают «по очереди» с уже известными голосами (так первые фразы, на которых голос ещё
    не выучен, плодят лишних собеседников), а заново группируют все фразы сразу, как после созвона. Номера при этом
    держатся стабильными: группа получает номер, который больше всего её фраз уже носили. Если пересчёт поменял
    подпись у прошлых фраз, это видно в drain_changes() — транскрипт их переподпишет.
    """

    embed: Callable[[np.ndarray], np.ndarray]
    threshold: float = SAME_SPEAKER
    voices: list[_Voice] = field(default_factory=list)  # для фраз без ключа (без истории): прежнее сравнение по очереди
    last: int = 1
    history: list[Sample] = field(default_factory=list)
    short: list[Sample] = field(default_factory=list)  # короткие фразы: подписаны по ближайшему голосу, в группы не входят
    _centroids: dict[int, np.ndarray] = field(default_factory=dict)
    _changes: dict[float, int] = field(default_factory=dict)
    _dim: int = 0  # размерность отпечатков этой записи: чужая размерность отпечаток отравляет, как пустой
    _since_regroup: int = 0  # длинных фраз с прошлого полного пересчёта кластеров (аудит A-05)

    def assign(self, audio: np.ndarray, key: float | None = None) -> int:
        try:
            audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        except (TypeError, ValueError):
            return self.last  # звука нет или он не массив: подпись прежняя, а не TypeError на len
        if key is not None:
            try:
                key = float(key)
            except (TypeError, ValueError):
                key = None  # ключ мусором: фраза как без истории, битый ключ в историю не попадает
            else:
                if key != key or key in (float("inf"), float("-inf")):
                    key = None
        seconds = len(audio) / SAMPLE_RATE
        if seconds < MIN_SHORT_S or (key is None and seconds < MIN_EMBED_S):
            return self.last  # короткое «да», «угу» — скорее всего, тот же человек
        if not callable(self.embed):
            return self.last  # отпечаток посчитать нечем: подпись прежняя, история не отравлена
        vector = self.embed(audio)
        if not _usable_vector(vector):
            return self.last  # пустой/битый отпечаток не отравляет историю: иначе regroup падал на каждой следующей фразе
        if self._dim and int(np.asarray(vector).size) != self._dim:
            return self.last  # отпечаток другой размерности ронял бы vstack на каждом следующем regroup
        self._dim = int(np.asarray(vector).size)
        vector = _unit(vector)  # дальше только единичные отпечатки: скалярные произведения не переполняются
        if key is None:
            self.last = self._label_for(vector)
            return self.last
        if seconds < MIN_EMBED_S:
            label = self._nearest(vector) or self.last
            self.short.append(Sample(key, vector, seconds, label))
        else:
            self.history.append(Sample(key, vector, seconds, 0))
            self._since_regroup += 1
            # Полная перегруппировка всех фраз на каждой длинной реплике к концу длинного созвона
            # стоит секунды (кластеризация O(n²)+): между пересчётами подписываем по ближайшему
            # центроиду, а следующий пересчёт (или flush перед уточнением) поправит номера задним числом.
            if len(self.history) <= REGROUP_ALWAYS_UNTIL or self._since_regroup >= REGROUP_EVERY or not self._centroids:
                self.flush()
                label = self.history[-1].label
            else:
                label = self._nearest(vector) or self.last
                self.history[-1] = replace(self.history[-1], label=label)
        self.last = label
        return label

    def flush(self) -> None:
        """Полный пересчёт кластеров, если с прошлого накопились фразы. Зовёт сессия перед уточнением."""
        if self._since_regroup:
            self._regroup()
            self._since_regroup = 0

    def drain_changes(self) -> dict[float, int]:
        """Прошлые фразы, чья подпись поменялась после пересчёта: ключ фразы -> новый номер."""
        changes, self._changes = self._changes, {}
        return changes

    def _regroup(self) -> None:
        vectors = [s.vector for s in self.history]
        clusters = cluster_samples(vectors, [s.seconds for s in self.history])
        numbers = stable_numbers(clusters, [s.label for s in self.history])
        regrouped = []
        for sample, number in zip(self.history, numbers, strict=True):
            if sample.label and sample.label != number:
                self._changes[sample.key] = number
            regrouped.append(replace(sample, label=number) if sample.label != number else sample)
        self.history = regrouped
        self._centroids = cluster_centroids(vectors, [s.seconds for s in regrouped], numbers)
        shorts = []
        for sample in self.short:  # короткие фразы идут за своим голосом, если он переехал
            number = self._nearest(sample.vector) or sample.label
            if number != sample.label:
                self._changes[sample.key] = number
                sample = replace(sample, label=number)  # noqa: PLW2901 — дальше фраза идёт в новый список
            shorts.append(sample)
        self.short = shorts

    def _nearest(self, vector: np.ndarray) -> int | None:
        if not self._centroids:
            return None
        scores = {number: float(vector @ centroid) for number, centroid in self._centroids.items()}
        best = max(scores, key=scores.__getitem__)
        return best if scores[best] >= SHORT_SAME else None

    def _label_for(self, vector: np.ndarray) -> int:
        if self.voices:
            scores = [float(vector @ v.centroid) for v in self.voices]
            best = int(np.argmax(scores))
            if scores[best] >= self.threshold or len(self.voices) >= MAX_SPEAKERS:
                voice = self.voices[best]
                self.voices[best] = _Voice(voice.total + vector, voice.count + 1)
                return best + 1
        self.voices.append(_Voice(vector))
        return len(self.voices)


def stable_numbers(clusters: list[int], previous: list[int]) -> list[int]:
    """Номера групп для показа. Группа получает номер, который носило больше всего её фраз: «Собеседник 2» остаётся
    «Собеседником 2», даже если пересчёт перетасовал группы. Новой группе — наименьший свободный номер с 1."""
    overlap = Counter((c, p) for c, p in zip(clusters, previous, strict=True) if p >= 1)
    numbers: dict[int, int] = {}
    used: set[int] = set()
    for (cluster, number), _count in sorted(overlap.items(), key=lambda kv: (-kv[1], kv[0][1], kv[0][0])):
        if cluster in numbers or number in used:
            continue
        numbers[cluster] = number
        used.add(number)
    for cluster in dict.fromkeys(clusters):  # по порядку первого появления
        if cluster not in numbers:
            free = next(n for n in count(1) if n not in used)
            numbers[cluster] = free
            used.add(free)
    return [numbers[c] for c in clusters]


# ---------- уточнение после созвона ----------

OFFLINE_SAME = 0.50  # близость голосов при группировке всех фраз сразу (подобрано на стенде tools/diar_bench.py)
TINY_SECONDS = 3.0  # группа короче — скорее всего, осколок чужого голоса, а не новый человек
TINY_MERGE = 0.47  # осколок сливаем с ближайшим голосом, если он заметно похож (разные люди дают около 0.43)


def cluster_samples(vectors: list[np.ndarray], seconds: list[float], threshold: float = OFFLINE_SAME) -> list[int]:
    """Номера кластеров 0, 1, 2… по порядку первого появления для каждого отпечатка.

    Иерархическая кластеризация со средней связью по косинусному расстоянию: смотрит на все фразы сразу, а не
    по очереди, поэтому первые фразы, на которых голос ещё не «выучен», попадают в правильную группу.
    """
    if not isinstance(vectors, (list, tuple)) or not vectors:
        return []  # отпечатков не назвали — кластеров нет, а не TypeError на len
    count = len(vectors)
    if count == 1:
        return [0]
    if not isinstance(seconds, (list, tuple)) or len(seconds) != count:
        given = len(seconds) if isinstance(seconds, (list, tuple)) else 0
        raise ValueError(f"Отпечатков {count}, а длительностей {given}: списки обязаны быть одной длины")
    usable = [_usable_vector(vector) for vector in vectors]
    if any(usable):
        # размерность основной массы голосов: чужая — битый отпечаток, иначе vstack всей выборки падает
        dim = Counter(int(np.asarray(v).size) for v, ok in zip(vectors, usable, strict=True) if ok).most_common(1)[0][0]
        usable = [ok and int(np.asarray(v).size) == dim for v, ok in zip(vectors, usable, strict=True)]
    if not all(usable):
        # нулевой/NaN-отпечаток роняет scipy на всей выборке: кластеризуем только годные,
        # битые фразы каждая остаётся своим осколком и не уводит чужие группы
        placed: list[int] = [0] * count
        valid = [i for i, ok in enumerate(usable) if ok]
        valid_labels = (cluster_samples([vectors[i] for i in valid], [seconds[i] for i in valid], threshold)
                        if valid else [])
        for i, label in zip(valid, valid_labels, strict=True):
            placed[i] = label
        spare = max(valid_labels, default=-1) + 1
        for i, ok in enumerate(usable):
            if not ok:
                placed[i] = spare
                spare += 1
        return _renumber(placed)
    from scipy.cluster.hierarchy import fcluster, linkage

    matrix = np.vstack([_unit(vector) for vector in vectors])  # единичные строки: ни inf, ни нулевых расстояний
    tree = linkage(matrix, method="average", metric="cosine")
    labels = fcluster(tree, t=1.0 - threshold, criterion="distance") - 1
    labels = _merge_small(matrix, np.asarray(seconds, dtype=np.float64), labels)
    return _renumber(labels.tolist())


def _centroids(matrix: np.ndarray, seconds: np.ndarray, labels: np.ndarray) -> dict[int, np.ndarray]:
    result = {}
    for label in sorted(set(labels.tolist())):
        members = labels == label
        total = (matrix[members] * seconds[members, None]).sum(axis=0)  # длинные фразы весят больше коротких
        result[label] = total / (np.linalg.norm(total) or 1.0)
    return result


def _merge_small(matrix: np.ndarray, seconds: np.ndarray, labels: np.ndarray) -> np.ndarray:
    """Сливает мелкие кластеры (осколки) с ближайшим голосом; если кластеров больше MAX_SPEAKERS — самые мелкие в первую очередь."""
    labels = labels.copy()
    while True:
        centroids = _centroids(matrix, seconds, labels)
        if len(centroids) < 2:
            return labels
        totals = {label: float(seconds[labels == label].sum()) for label in centroids}
        overflow = len(centroids) > MAX_SPEAKERS
        merged = False
        for label in sorted(totals, key=totals.__getitem__):  # от самых коротких
            if totals[label] >= TINY_SECONDS and not overflow:
                return labels  # остальные ещё длиннее: это настоящие собеседники
            similarity = {other: float(centroids[label] @ vec) for other, vec in centroids.items() if other != label}
            nearest = max(similarity, key=similarity.__getitem__)
            if overflow or similarity[nearest] >= TINY_MERGE:
                labels[labels == label] = nearest
                merged = True
                break
        if not merged:
            return labels


def _renumber(labels: list[int]) -> list[int]:
    order: dict[int, int] = {}
    for label in labels:
        order.setdefault(label, len(order))
    return [order[label] for label in labels]


def cluster_centroids(vectors: list[np.ndarray], seconds: list[float], labels: list[int]) -> dict[int, np.ndarray]:
    """Усреднённый голос каждого кластера: нужен, чтобы узнавать знакомых и запоминать новых."""
    if not isinstance(vectors, (list, tuple)) or not vectors:
        return {}  # отпечатков не назвали — центроидов нет, а не TypeError на len
    if (not isinstance(seconds, (list, tuple)) or not isinstance(labels, (list, tuple))
            or len(seconds) != len(vectors) or len(labels) != len(vectors)):
        raise ValueError("Отпечатки, длительности и метки обязаны быть одной длины")
    result: dict[int, np.ndarray] = {}
    for label in sorted({label for label in labels if label is not None}):  # None-метка — битая фраза без центроида
        members = [i for i, value in enumerate(labels) if value == label]
        dim = int(np.asarray(vectors[members[0]]).size)
        rows = [(_unit(vectors[i]), seconds[i]) for i in members
                if int(np.asarray(vectors[i]).size) == dim and np.any(_unit(vectors[i]))]
        if not rows:
            result[label] = np.zeros(dim, dtype=np.float64)  # все отпечатки кластера битые: центроид никого не сманит
            continue
        matrix = np.vstack([row for row, _weight in rows])
        weights = np.asarray([weight for _row, weight in rows], dtype=np.float64)
        total = (matrix * weights[:, None]).sum(axis=0)  # длинные фразы весят больше коротких
        result[label] = _unit(total) if np.isfinite(total).all() else np.zeros(dim, dtype=np.float64)
    return result
