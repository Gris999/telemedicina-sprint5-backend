"""Algoritmos del Sprint 5. Son funciones puras para poder probarlas sin base de datos."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Sequence

import numpy as np


# ---------------------------------------------------------------- CU40 rPPG (POS)
def _pasa_banda(x: np.ndarray, fs: float, f_min: float, f_max: float) -> np.ndarray:
    """Filtro pasa banda en frecuencia (anula fuera de [f_min, f_max])."""
    espectro = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / fs)
    espectro[(f < f_min) | (f > f_max)] = 0
    return np.fft.irfft(espectro, n=len(x))


def _frecuencia_dominante(x: np.ndarray, fs: float, f_min: float, f_max: float):
    ventana = np.hanning(len(x))
    p = np.abs(np.fft.rfft((x - x.mean()) * ventana)) ** 2
    f = np.fft.rfftfreq(len(x), 1 / fs)
    banda = (f >= f_min) & (f <= f_max)
    if not banda.any() or p[banda].sum() == 0:
        return None, 0.0
    i = np.argmax(p[banda])
    pico = f[banda][i]
    # calidad = energía alrededor del pico / energía de la banda (SNR simple)
    cerca = banda & (np.abs(f - pico) <= 0.1)
    return float(pico), float(p[cerca].sum() / p[banda].sum())


def algoritmo_pos(rgb: np.ndarray, fs: float) -> np.ndarray:
    """Plane-Orthogonal-to-Skin (Wang et al., 2017). rgb: (N, 3) promedio de la piel por fotograma."""
    n = len(rgb)
    l = int(1.6 * fs)
    h = np.zeros(n)
    for t in range(0, n - l + 1):
        c = rgb[t:t + l].T
        cn = c / c.mean(axis=1, keepdims=True)
        s1 = cn[1] - cn[2]
        s2 = cn[1] + cn[2] - 2 * cn[0]
        alfa = s1.std() / (s2.std() + 1e-9)
        p = s1 + alfa * s2
        h[t:t + l] += p - p.mean()
    return h


@dataclass
class ResultadoRppg:
    lpm: int | None
    rpm: int | None
    calidad: float
    consistencia: float = 0.0
    confiable: bool = False
    respiracion_confiable: bool = False


UMBRAL_SNR_PULSO = 0.15
UMBRAL_CONSISTENCIA = 0.60


def _consistencia(senal: np.ndarray, fs: float, f_min: float, f_max: float, ventana_s: float, f_ref: float):
    """Fracción de ventanas deslizantes cuyo pico coincide (±6 lpm) con la frecuencia global."""
    n, paso = int(ventana_s * fs), int(ventana_s * fs / 4)
    picos = [_frecuencia_dominante(senal[i:i + n], fs, f_min, f_max)[0] for i in range(0, len(senal) - n + 1, paso)]
    picos = [p for p in picos if p]
    if not picos or not f_ref:
        return 0.0
    return float(np.mean([abs(p - f_ref) * 60 <= 6 for p in picos]))


def estimar_signos(rgb: Sequence[Sequence[float]], fps: float) -> ResultadoRppg:
    """Pulso (POS) y respiración; solo se informan si la señal es fuerte (SNR) y estable en el tiempo."""
    x = np.asarray(rgb, dtype=float)
    if x.ndim != 2 or x.shape[1] != 3 or len(x) < fps * 10:
        raise ValueError("Se requieren al menos 10 s de muestras RGB")
    pulso = _pasa_banda(algoritmo_pos(x, fps), fps, 0.7, 4.0)
    f_c, q_c = _frecuencia_dominante(pulso, fps, 0.7, 4.0)
    cons = _consistencia(pulso, fps, 0.7, 4.0, 8.0, f_c)
    confiable = bool(f_c and q_c >= UMBRAL_SNR_PULSO and cons >= UMBRAL_CONSISTENCIA)
    # respiración: modulación lenta de la intensidad (0.1-0.5 Hz); exige pico claro
    resp = _pasa_banda(x.mean(axis=1), fps, 0.1, 0.5)
    f_r, q_r = _frecuencia_dominante(resp, fps, 0.1, 0.5)
    resp_ok = bool(confiable and f_r and q_r >= 0.45 and len(x) >= fps * 20)
    return ResultadoRppg(round(f_c * 60) if confiable else None, round(f_r * 60) if resp_ok else None,
                         round(q_c, 3), round(cons, 2), confiable, resp_ok)


# ---------------------------------------------------------------- CU44 tos
def caracteristicas_audio(muestras: Sequence[float], fs: int) -> Dict[str, float]:
    x = np.asarray(muestras, dtype=float)
    if len(x) < fs // 2:
        raise ValueError("Audio demasiado corto")
    x = x / (np.abs(x).max() + 1e-9)
    trama = int(0.025 * fs)
    paso = int(0.010 * fs)
    tramas = np.array([x[i:i + trama] for i in range(0, len(x) - trama, paso)])
    energia = (tramas ** 2).mean(axis=1)
    zcr = (np.abs(np.diff(np.sign(tramas), axis=1)) > 0).mean(axis=1)
    espectro = np.abs(np.fft.rfft(tramas * np.hanning(trama), axis=1))
    f = np.fft.rfftfreq(trama, 1 / fs)
    centroide = (espectro * f).sum(axis=1) / (espectro.sum(axis=1) + 1e-9)
    # episodios de tos: energía suavizada (50 ms) que supera el umbral; las partes de una misma tos
    # (explosión + cola o eco) a menos de 350 ms se unen, y se descartan ruidos de menos de 60 ms
    suave = np.convolve(energia, np.ones(5) / 5, mode="same")
    umbral = max(4 * np.median(suave), 0.08 * suave.max()) + 1e-6
    activo = suave > umbral
    tramos, ini = [], None
    for i, a in enumerate(np.append(activo, False)):
        if a and ini is None:
            ini = i
        elif not a and ini is not None:
            tramos.append([ini, i]); ini = None
    unidos = []
    for t in tramos:
        if unidos and t[0] - unidos[-1][1] < 35:
            unidos[-1][1] = t[1]
        else:
            unidos.append(t)
    episodios = sum(1 for t in unidos if t[1] - t[0] >= 6)
    sel = activo if activo.any() else np.ones_like(activo)
    return {"episodios": int(episodios), "centroide_hz": float(centroide[sel].mean()),
            "zcr": float(zcr[sel].mean()), "energia_activa": float(energia[sel].mean())}


def clasificar_tos(c: Dict[str, float]):
    """Reglas: la tos seca tiene más energía en alta frecuencia; la productiva es más grave y ruidosa."""
    if c["episodios"] == 0:
        return "SIN_TOS", 0.9
    # Una tos es un estallido ruidoso (en COUGHVID el 99 % tiene zcr >= 0.076). Un zumbido, un tono o una voz
    # grave tienen zcr muy bajo: no es tos aunque haya energía.
    if c["zcr"] < 0.05:
        return "SIN_TOS", 0.8
    puntaje = (c["centroide_hz"] - 1500) / 800 + (c["zcr"] - 0.15) / 0.1
    prob_seca = 1 / (1 + math.exp(-puntaje))
    return ("SECA", round(prob_seca, 3)) if prob_seca >= 0.5 else ("PRODUCTIVA", round(1 - prob_seca, 3))


# ---------------------------------------------------------------- CU44 modelo entrenado (COUGHVID)
def _mel_banco(fs: int, n_fft: int, n_mel: int = 40) -> np.ndarray:
    def hz2mel(h): return 2595 * np.log10(1 + h / 700)
    def mel2hz(m): return 700 * (10 ** (m / 2595) - 1)
    puntos = mel2hz(np.linspace(hz2mel(50), hz2mel(fs / 2), n_mel + 2))
    bins = np.floor((n_fft + 1) * puntos / fs).astype(int)
    banco = np.zeros((n_mel, n_fft // 2 + 1))
    for m in range(1, n_mel + 1):
        a, b, c = bins[m - 1], bins[m], bins[m + 1]
        for k in range(a, b):
            banco[m - 1, k] = (k - a) / max(b - a, 1)
        for k in range(b, c):
            banco[m - 1, k] = (c - k) / max(c - b, 1)
    return banco


def vector_tos(muestras: Sequence[float], fs: int) -> np.ndarray:
    """46 características: media y desvío de 20 MFCC + centroide, ZCR y energía (media y desvío)."""
    x = np.asarray(muestras, dtype=float)
    if len(x) < fs // 2:
        raise ValueError("Audio demasiado corto")
    x = x / (np.abs(x).max() + 1e-9)
    n_fft, paso = int(0.025 * fs), int(0.010 * fs)
    tramas = np.array([x[i:i + n_fft] for i in range(0, len(x) - n_fft, paso)])
    energia = (tramas ** 2).mean(axis=1)
    activo = energia > max(4 * np.median(energia), 1e-6)
    if activo.sum() >= 5:
        tramas, energia = tramas[activo], energia[activo]
    esp = np.abs(np.fft.rfft(tramas * np.hanning(n_fft), axis=1)) ** 2
    mel = np.log(esp @ _mel_banco(fs, n_fft).T + 1e-10)
    k = np.arange(mel.shape[1])
    dct = np.cos(np.pi / mel.shape[1] * (k + 0.5)[None, :] * np.arange(20)[:, None])
    mfcc = mel @ dct.T
    f = np.fft.rfftfreq(n_fft, 1 / fs)
    centroide = (esp * f).sum(axis=1) / (esp.sum(axis=1) + 1e-9) / 1000
    zcr = (np.abs(np.diff(np.sign(tramas), axis=1)) > 0).mean(axis=1)
    loge = np.log(energia + 1e-10)
    return np.concatenate([mfcc.mean(0), mfcc.std(0), [centroide.mean(), centroide.std(), zcr.mean(), zcr.std(),
                                                       loge.mean(), loge.std()]])


_MODELO_TOS = None


def modelo_tos():
    """Red neuronal pequeña (MLP) entrenada con COUGHVID; pesos en modelos/tos_mlp.json."""
    global _MODELO_TOS
    if _MODELO_TOS is None:
        import json
        from pathlib import Path
        ruta = Path(__file__).parent / "modelos" / "tos_mlp.json"
        if not ruta.exists():
            return None
        _MODELO_TOS = json.loads(ruta.read_text())
    return _MODELO_TOS


def predecir_tos(v: np.ndarray, m: dict):
    """Propagación hacia adelante del MLP exportado (ReLU + softmax)."""
    h = (np.asarray(v) - np.asarray(m["media"])) / np.asarray(m["escala"])
    capas = list(zip(m["pesos"], m["sesgos"]))
    for i, (w, b) in enumerate(capas):
        h = h @ np.asarray(w) + np.asarray(b)
        if i < len(capas) - 1:
            h = np.maximum(h, 0)
    if h.size == 1:  # binario: scikit-learn deja una sola neurona sigmoide = P(clases[1])
        p1 = float(1 / (1 + np.exp(-h[0])))
        p = np.array([1 - p1, p1])
    else:
        e = np.exp(h - h.max())
        p = e / e.sum()
    i = int(p.argmax())
    return m["clases"][i], round(float(p[i]), 3)


# ---------------------------------------------------------------- CU43 priorización
# Raíces (sin tildes) para reconocer variantes: "sangra", "sangrado", "sangró"; "crece", "creció", "creciendo"...
PALABRAS_ALTA = {"sangr": 3, "pus": 2, "fiebre": 2, "hinch": 1.5, "dolor intenso": 3, "mucho dolor": 3, "negr": 2,
                 "oscur": 1.5, "crec": 1.5, "agrand": 1.5, "cambi": 1, "irregular": 1.5, "infecc": 2, "supur": 2,
                 "herida": 1, "no cicatriza": 2, "no sana": 2}
PALABRAS_BAJA = {"leve": -1, "pequen": -0.5, "estetic": -1.5, "control": -1}


_MODELO_PIEL = None


def modelo_piel():
    """MobileNetV3 ajustado con ISIC (ONNX). Devuelve (sesión, configuración) o None si no está disponible."""
    global _MODELO_PIEL
    if _MODELO_PIEL is None:
        import json
        from pathlib import Path
        ruta = Path(__file__).parent / "modelos" / "piel.onnx"
        try:
            import onnxruntime as ort
            _MODELO_PIEL = (ort.InferenceSession(str(ruta), providers=["CPUExecutionProvider"]),
                            json.loads(ruta.with_suffix(".json").read_text()))
        except Exception:  # noqa: BLE001 - sin modelo se prioriza solo por texto
            return None
    return _MODELO_PIEL


def nitidez(foto_b64: str) -> float:
    """Varianza del laplaciano: < 6 = foto borrosa (medido en fotos ISIC y de pastillas)."""
    import base64, io
    from PIL import Image
    g = np.asarray(Image.open(io.BytesIO(base64.b64decode(foto_b64.split(",")[-1]))).convert("L").resize((256, 256)), float)
    lap = g[1:-1, 1:-1] * 4 - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    return float(lap.var())


def fotos_nitidas(fotos_b64: Sequence[str]) -> list:
    salida = []
    for f in fotos_b64:
        try:
            if nitidez(f) >= 6:
                salida.append(f)
        except Exception:  # noqa: BLE001
            pass
    return salida


def probabilidad_lesion(fotos_b64: Sequence[str]):
    """Probabilidad máxima de lesión sospechosa entre las fotos (None si no hay modelo o fotos válidas)."""
    import base64
    import io
    m = modelo_piel()
    if m is None or not fotos_b64:
        return None
    from PIL import Image
    ses, cfg = m
    t = cfg["tam"]
    probs = []
    for f in fotos_b64:
        try:
            img = Image.open(io.BytesIO(base64.b64decode(f.split(",")[-1]))).convert("RGB")
        except Exception:  # noqa: BLE001
            continue
        lado = min(img.size)
        img = img.crop(((img.width - lado) // 2, (img.height - lado) // 2,
                        (img.width + lado) // 2, (img.height + lado) // 2)).resize((t, t))
        x = (np.asarray(img, np.float32) / 255 - np.array(cfg["media"], np.float32)) / np.array(cfg["desv"], np.float32)
        logits = ses.run(None, {"imagen": x.transpose(2, 0, 1)[None]})[0][0]
        e = np.exp(logits - logits.max())
        probs.append(float(e[cfg["clases"].index("maligna")] / e.sum()))
    return round(max(probs), 3) if probs else None


def priorizar(descripcion: str, n_fotos: int, prob_imagen: float | None = None):
    """Prioridad combinando la IA de imagen (si hay foto) con señales de alarma del texto."""
    import unicodedata
    t = "".join(c for c in unicodedata.normalize("NFD", descripcion.lower()) if unicodedata.category(c) != "Mn")
    puntaje = sum(p for k, p in PALABRAS_ALTA.items() if k in t) + sum(p for k, p in PALABRAS_BAJA.items() if k in t)
    puntaje += 0.3 * min(n_fotos, 3)
    if prob_imagen is not None:
        puntaje += 6 * (prob_imagen - 0.5)
    prob = 1 / (1 + math.exp(-(puntaje - 2)))
    # Lesión con alta sospecha en la foto: urgente aunque el texto sea vago (detecta >90 % de malignas, ver piel.json)
    if prob_imagen is not None and prob_imagen >= 0.7:
        prob = max(prob, 0.7 + 0.3 * (prob_imagen - 0.7) / 0.3)
    elif prob_imagen is not None and prob_imagen >= 0.5:
        prob = max(prob, 0.4)
    if prob >= 0.7:
        return "ALTA", round(prob, 3), 4
    if prob >= 0.4:
        return "MEDIA", round(prob, 3), 24
    return "BAJA", round(prob, 3), 72


# ---------------------------------------------------------------- CU39 rostro
def similitud_coseno(a: Sequence[float], b: Sequence[float]) -> float:
    va, vb = np.asarray(a, float), np.asarray(b, float)
    if va.shape != vb.shape or va.size == 0:
        raise ValueError("Los vectores faciales deben tener la misma dimensión")
    return float(va @ vb / (np.linalg.norm(va) * np.linalg.norm(vb) + 1e-9))


UMBRAL_ROSTRO = 0.80


# ---------------------------------------------------------------- CU46 inasistencia
_MODELO_INASISTENCIA = None


def modelo_inasistencia() -> dict:
    """Regresión logística entrenada con 110.527 citas reales (modelos/inasistencias.json)."""
    global _MODELO_INASISTENCIA
    if _MODELO_INASISTENCIA is None:
        import json
        from pathlib import Path
        _MODELO_INASISTENCIA = json.loads((Path(__file__).parent / "modelos" / "inasistencias.json").read_text())
    return _MODELO_INASISTENCIA


def riesgo_inasistencia(f: Dict[str, float]):
    """Probabilidad de que el paciente falte y nivel (ALTO = 20 % de mayor riesgo en la prueba)."""
    m = modelo_inasistencia()
    v = {"inasistencias_previas": f.get("inasistencias_previas", 0), "citas_previas": f.get("citas_previas", 0),
         "log_dias_anticipacion": math.log1p(max(0.0, min(180.0, f.get("dias_anticipacion", 0)))),
         "primera_vez": f.get("primera_vez", 0), "edad_decadas": f.get("edad", 40) / 10,
         "recordatorio": f.get("recordatorio", 0), "lunes": f.get("lunes", 0), "sabado": f.get("sabado", 0)}
    z = m["intercepto"] + sum(m["coeficientes"][k] * float(x) for k, x in v.items())
    p = 1 / (1 + math.exp(-z))
    return round(p, 3), ("ALTO" if p >= m["umbral_alto"] else "MEDIO" if p >= m["umbral_medio"] else "BAJO")


# ---------------------------------------------------------------- CU47 umbral epidemiológico
def umbral_semanal(historial: List[int]) -> float:
    """Media + 2 desviaciones de las semanas previas (método tipo EARS C2). Mínimo 3 casos."""
    if not historial:
        return 3.0
    h = np.asarray(historial, float)
    return max(3.0, float(h.mean() + 2 * h.std()))


def lunes(d: date) -> date:
    from datetime import timedelta
    return d - timedelta(days=d.weekday())


# ---------------------------------------------------------------- CU45 YOLOv8n-cls (pastillas)
_MODELO_PASTILLAS = None


def modelo_pastillas():
    """YOLOv8n-cls entrenado con fotos de las pastillas (ONNX). None si aún no fue entrenado."""
    global _MODELO_PASTILLAS
    if _MODELO_PASTILLAS is None:
        import json
        from pathlib import Path
        ruta = Path(__file__).parent / "modelos" / "pastillas.onnx"
        try:
            import onnxruntime as ort
            ses = ort.InferenceSession(str(ruta), providers=["CPUExecutionProvider"])
            _MODELO_PASTILLAS = (ses, json.loads(ruta.with_suffix(".json").read_text()))
        except Exception:  # noqa: BLE001
            return None
    return _MODELO_PASTILLAS


def reconocer_pastilla(foto_b64: str):
    """Devuelve (medicamento, confianza) con el mismo preprocesado de Ultralytics (recorte central, 0..1)."""
    import base64
    import io
    from PIL import Image
    m = modelo_pastillas()
    if m is None:
        return None
    ses, cfg = m
    t = cfg["tam"]
    img = Image.open(io.BytesIO(base64.b64decode(foto_b64.split(",")[-1]))).convert("RGB")
    lado = min(img.size)
    img = img.crop(((img.width - lado) // 2, (img.height - lado) // 2,
                    (img.width + lado) // 2, (img.height + lado) // 2)).resize((t, t))
    x = np.asarray(img, np.float32) / 255
    giros = [np.rot90(x, k) for k in range(4)] if cfg.get("tta") else [x]  # promedio de 4 giros: robusto a la orientación
    p = np.mean([ses.run(None, {ses.get_inputs()[0].name: g.transpose(2, 0, 1)[None].copy()})[0][0] for g in giros], axis=0)
    i = int(np.argmax(p))
    return cfg["clases"][i], round(float(p[i]), 3)


# Nombres comunes de los códigos CIE-10 más frecuentes (para mostrar en vigilancia epidemiológica)
NOMBRES_CIE = {
    "A09": "Diarrea y gastroenteritis", "A90": "Dengue", "A91": "Dengue grave", "B05": "Sarampión", "B01": "Varicela",
    "J00": "Resfriado común", "J02": "Faringitis aguda", "J03": "Amigdalitis aguda", "J06": "Infección respiratoria alta",
    "J09": "Gripe (influenza)", "J10": "Gripe (influenza)", "J11": "Gripe (influenza)", "J12": "Neumonía viral",
    "J18": "Neumonía", "J20": "Bronquitis aguda", "J45": "Asma", "U07": "COVID-19", "A15": "Tuberculosis",
    "B34": "Infección viral", "H10": "Conjuntivitis", "N39": "Infección urinaria", "K29": "Gastritis",
    "I10": "Hipertensión", "E11": "Diabetes tipo 2", "A01": "Fiebre tifoidea", "B54": "Malaria", "A27": "Leptospirosis",
}


# ---------------------------------------------------------------- CU44 tos v2 (modelos ONNX)
def _segmentos_tos(energia: np.ndarray):
    """Tramos de tos (índices de trama) con la misma lógica que caracteristicas_audio."""
    suave = np.convolve(energia, np.ones(5) / 5, mode="same")
    umbral = max(4 * np.median(suave), 0.08 * suave.max()) + 1e-12
    activo = suave > umbral
    tramos, ini = [], None
    for i, a in enumerate(np.append(activo, False)):
        if a and ini is None:
            ini = i
        elif not a and ini is not None:
            tramos.append([ini, i]); ini = None
    unidos = []
    for t in tramos:
        if unidos and t[0] - unidos[-1][1] < 35:
            unidos[-1][1] = t[1]
        else:
            unidos.append(t)
    return [t for t in unidos if t[1] - t[0] >= 6]


def vector_tos_v2(muestras: Sequence[float], fs: int) -> np.ndarray:
    """82 características robustas al micrófono: MFCC (media, desvío, delta), forma del espectro,
    reparto de energía por bandas y forma temporal de cada tos. Se usa igual al entrenar y al predecir."""
    x = np.asarray(muestras, dtype=float)
    if len(x) < fs // 2:
        raise ValueError("Audio demasiado corto")
    x = x - x.mean()
    x = x / (np.abs(x).max() + 1e-9)
    n_fft, paso = int(0.025 * fs), int(0.010 * fs)
    tramas = np.array([x[i:i + n_fft] for i in range(0, len(x) - n_fft, paso)])
    energia = (tramas ** 2).mean(axis=1)
    segs = _segmentos_tos(energia)
    sel = np.zeros(len(tramas), bool)
    for a, b in segs:
        sel[a:b] = True
    if sel.sum() < 5:
        sel[:] = energia > np.median(energia)
    t = tramas[sel]
    esp = np.abs(np.fft.rfft(t * np.hanning(n_fft), axis=1)) ** 2 + 1e-12
    f = np.fft.rfftfreq(n_fft, 1 / fs)
    mel = np.log(esp @ _mel_banco(fs, n_fft).T + 1e-10)
    k = np.arange(mel.shape[1])
    mfcc = mel @ np.cos(np.pi / mel.shape[1] * (k + 0.5)[None, :] * np.arange(20)[:, None]).T
    delta = np.diff(mfcc, axis=0) if len(mfcc) > 1 else np.zeros_like(mfcc)
    total = esp.sum(axis=1)
    centroide = (esp * f).sum(1) / total
    ancho = np.sqrt((esp * (f[None, :] - centroide[:, None]) ** 2).sum(1) / total)
    acum = np.cumsum(esp, axis=1) / total[:, None]
    rolloff = f[(acum < 0.85).sum(1).clip(0, len(f) - 1)]
    planitud = np.exp(np.log(esp).mean(1)) / esp.mean(1)
    zcr = (np.abs(np.diff(np.sign(t), axis=1)) > 0).mean(1)
    bandas = [(0, 300), (300, 700), (700, 1500), (1500, 3000), (3000, 5000), (5000, fs / 2)]
    reparto = np.array([esp[:, (f >= a) & (f < b)].sum() for a, b in bandas]) / esp.sum()
    durs = np.array([(b - a) * 0.010 for a, b in segs]) if segs else np.array([0.0])
    ataque = []
    for a, b in segs:
        e = energia[a:b]
        ataque.append((int(e.argmax()) + 1) / len(e))
    loge = np.log(energia[sel] + 1e-10)
    return np.concatenate([
        mfcc.mean(0), mfcc.std(0), np.abs(delta).mean(0)[:12],
        [centroide.mean() / 1000, centroide.std() / 1000, ancho.mean() / 1000, rolloff.mean() / 1000,
         planitud.mean(), planitud.std(), zcr.mean(), zcr.std(), loge.std()],
        np.log(reparto + 1e-6),
        [len(segs), durs.mean(), durs.std(), np.mean(ataque) if ataque else 0.0, sel.mean()],
    ]).astype(np.float32)


_TOS_V2 = None


def modelos_tos_v2():
    """Carga los dos modelos ONNX de tos (tipo y salud) y sus umbrales; None si no existen."""
    global _TOS_V2
    if _TOS_V2 is None:
        import json
        from pathlib import Path
        base = Path(__file__).parent / "modelos"
        if not (base / "tos_v2.json").exists():
            return None
        import onnxruntime as ort
        meta = json.loads((base / "tos_v2.json").read_text())
        _TOS_V2 = {t: (ort.InferenceSession(str(base / f"tos_{t}.onnx"), providers=["CPUExecutionProvider"]), meta[t])
                   for t in ("tipo", "salud")}
    return _TOS_V2


def predecir_tos_v2(v: np.ndarray, modelos: dict) -> Dict[str, tuple]:
    """Devuelve {'tipo': (clase|NO_CONCLUYENTE, prob), 'salud': (clase|NO_CONCLUYENTE, prob)}."""
    salida = {}
    for tarea, (sesion, meta) in modelos.items():
        res = sesion.run(None, {sesion.get_inputs()[0].name: v.reshape(1, -1).astype(np.float32)})
        p = np.asarray(res[1])[0]
        i = int(p.argmax())
        clase = meta["clases"][i] if p[i] >= meta["umbral"] else "NO_CONCLUYENTE"
        salida[tarea] = (clase, round(float(p[i]), 3))
    return salida
