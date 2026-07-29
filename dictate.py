"""
Dettatura vocale italiano -> prompt inglese per Claude Code.

Registra dal microfono, si ferma da sola al silenzio e stampa su stdout SOLO la
traduzione inglese finale, che diventa il prompt della skill /v.

Mentre registra mostra un overlay: barra di livello e trascrizione parziale in
italiano aggiornata dal vivo. L'overlay e' una finestra separata e non un
disegno nel terminale, perche' Claude Code esegue l'espansione della skill con
gli stream catturati e senza console visibile: qualsiasi cosa scritta li' non
comparirebbe.

Variabili d'ambiente:
  VOICE_MODEL   modello faster-whisper           (default: medium)
  VOICE_DEVICE  cuda | cpu | auto                (default: auto)
  VOICE_MIC     nome (anche parziale) o indice   (default: "Gruppo microfoni")
  VOICE_TASK    translate | transcribe           (default: translate)
  VOICE_LANG    lingua parlata                   (default: it)
  VOICE_MAXSEC  durata massima in secondi        (default: 120)
  VOICE_HANGSEC silenzio che chiude in secondi   (default: 1.6)
  VOICE_WAITSEC attesa iniziale prima di mollare (default: 10)
  VOICE_VAD     sensibilita' VAD 0..1            (default: 0.5)
  VOICE_NOUI    1 per disattivare l'overlay      (default: attivo)
"""

import glob
import os
import queue
import site
import sys
import threading
import time

SR = 16000
BLOCK = 1600  # 100 ms

MODEL = os.environ.get("VOICE_MODEL", "medium")
DEVICE = os.environ.get("VOICE_DEVICE", "auto")
TASK = os.environ.get("VOICE_TASK", "translate")
LANG = os.environ.get("VOICE_LANG", "it")
MAX_SEC = float(os.environ.get("VOICE_MAXSEC", "120"))
HANG_SEC = float(os.environ.get("VOICE_HANGSEC", "1.6"))
WAIT_SEC = float(os.environ.get("VOICE_WAITSEC", "10"))
VAD_THRESHOLD = float(os.environ.get("VOICE_VAD", "0.5"))
NO_UI = os.environ.get("VOICE_NOUI") == "1"
MIC_NAME = "Gruppo microfoni"   # microfono preferito, risolto per nome

MIN_SEC = 0.7          # sotto questa durata di parlato non chiudiamo
PARTIAL_EVERY = 1.5    # ogni quanto ricalcolare la trascrizione parziale
VAD_EVERY = 0.3        # ogni quanto rivalutare dove c'e' voce


# --- DLL CUDA dei pacchetti nvidia-*: su Windows vanno registrate a mano ----
def _register_cuda_dlls():
    if not hasattr(os, "add_dll_directory"):
        return
    roots = list(site.getsitepackages())
    try:
        roots.append(site.getusersitepackages())
    except Exception:
        pass
    for base in roots:
        for d in glob.glob(os.path.join(base, "nvidia", "*", "bin")):
            try:
                os.add_dll_directory(d)
            except OSError:
                pass


_register_cuda_dlls()

import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402


# --- stato condiviso fra il thread che registra e l'overlay ----------------
STATE = {"level": 0.0, "elapsed": 0.0, "text": "", "phase": "avvio", "done": False}
STATE_LOCK = threading.Lock()


def set_state(**kw):
    with STATE_LOCK:
        STATE.update(kw)


def get_state():
    with STATE_LOCK:
        return dict(STATE)


class Overlay:
    """Finestrella senza bordi, sempre in primo piano, che non ruba il focus.
    Va creata e aggiornata dal thread principale: Tk non e' thread-safe."""

    W, H = 660, 72

    def __init__(self):
        import tkinter as tk

        self.tk = tk
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        try:
            # su Windows evita che la finestra prenda il focus dal terminale
            self.root.attributes("-disabled", True)
        except tk.TclError:
            pass
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x, y = (sw - self.W) // 2, sh - self.H - 120
        self.root.geometry(f"{self.W}x{self.H}+{x}+{y}")
        self.root.configure(bg="#11141a")

        self.canvas = tk.Canvas(self.root, width=self.W, height=self.H,
                                bg="#11141a", highlightthickness=1,
                                highlightbackground="#2b323d")
        self.canvas.pack()
        self.bars = []
        for i in range(28):
            x0 = 18 + i * 9
            self.bars.append(self.canvas.create_rectangle(
                x0, 30, x0 + 5, 34, fill="#2b323d", width=0))
        self.time_id = self.canvas.create_text(
            self.W - 18, 26, text="0.0s", anchor="e",
            fill="#7d879b", font=("Consolas", 10))
        self.text_id = self.canvas.create_text(
            18, 52, text="", anchor="w", fill="#e6edf3",
            font=("Segoe UI", 10), width=self.W - 36)

    def refresh(self, st):
        lvl = max(0.0, min(1.0, st["level"] / 0.12))
        lit = int(lvl * len(self.bars))
        for i, b in enumerate(self.bars):
            if i < lit:
                h = 4 + int((i / len(self.bars) * 0.6 + 0.4) * 18)
                self.canvas.coords(b, 18 + i * 9, 34 - h, 18 + i * 9 + 5, 34)
                self.canvas.itemconfig(b, fill="#3fb950")
            else:
                self.canvas.coords(b, 18 + i * 9, 30, 18 + i * 9 + 5, 34)
                self.canvas.itemconfig(b, fill="#2b323d")
        self.canvas.itemconfig(self.time_id, text=f"{st['elapsed']:.1f}s")

        txt = st["text"] or ""
        if len(txt) > 110:
            txt = "…" + txt[-110:]
        if not txt:
            txt = {"avvio": "avvio…", "modello": "caricamento modello…",
                   "ascolto": "in ascolto…", "traduzione": "traduzione…"}.get(
                       st["phase"], "…")
            self.canvas.itemconfig(self.text_id, fill="#7d879b")
        else:
            self.canvas.itemconfig(self.text_id, fill="#e6edf3")
        self.canvas.itemconfig(self.text_id, text=txt)

    def run_until_done(self):
        def tick():
            st = get_state()
            try:
                self.refresh(st)
            except Exception:
                pass
            if st["done"]:
                self.root.quit()
            else:
                self.root.after(80, tick)

        self.root.after(80, tick)
        self.root.mainloop()

    def close(self):
        try:
            self.root.destroy()
        except Exception:
            pass


# --- fallback testuale, utile solo eseguendo lo script a mano --------------
class Console:
    def __init__(self):
        self.enabled = sys.stderr.isatty() if hasattr(sys.stderr, "isatty") else False

    def refresh(self, st):
        if not self.enabled:
            return
        try:
            sys.stderr.write(f"\r  {st['elapsed']:5.1f}s | {(st['text'] or st['phase'])[:90]}")
            sys.stderr.flush()
        except Exception:
            pass

    def clear(self):
        if self.enabled:
            try:
                sys.stderr.write("\r" + " " * 110 + "\r")
                sys.stderr.flush()
            except Exception:
                pass


# --- caricamento modello in parallelo alla registrazione --------------------
_model = None
_model_err = None
_model_ready = threading.Event()


def _load_model():
    global _model, _model_err
    try:
        from faster_whisper import WhisperModel

        order = [("cuda", "float16"), ("cpu", "int8")]
        if DEVICE == "cpu":
            order = [("cpu", "int8")]
        elif DEVICE == "cuda":
            order = [("cuda", "float16")]
        last = None
        for dev, ct in order:
            try:
                _model = WhisperModel(MODEL, device=dev, compute_type=ct)
                _model_ready.set()
                return
            except Exception as e:
                last = e
        _model_err = last
    except Exception as e:
        _model_err = e
    finally:
        _model_ready.set()


threading.Thread(target=_load_model, daemon=True).start()


def run_whisper(audio, task):
    segments, _ = _model.transcribe(
        audio,
        task=task,
        language=LANG,
        beam_size=5 if task == "translate" else 1,
        vad_filter=True,
        condition_on_previous_text=False,
    )
    return " ".join(s.text.strip() for s in segments).strip()


_vad = None
_vad_lock = threading.Lock()


def speech_spans(audio):
    """Intervalli di parlato secondo Silero VAD, in campioni. Il volume non
    entra nella decisione: un microfono con fondo alto mandava a vuoto
    qualsiasi soglia su RMS."""
    global _vad
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        with _vad_lock:
            if _vad is None:
                _vad = VadOptions(
                    threshold=VAD_THRESHOLD,
                    min_speech_duration_ms=200,
                    min_silence_duration_ms=int(HANG_SEC * 1000),
                    speech_pad_ms=200,
                )
        return get_speech_timestamps(audio, _vad, sampling_rate=SR)
    except Exception:
        return [{"start": 0, "end": audio.size}] if (np.abs(audio) > 0.05).any() else []


# --- microfono --------------------------------------------------------------
frames = []
audio_q = queue.Queue()


def on_audio(indata, frame_count, time_info, st):
    audio_q.put(indata[:, 0].copy())


def pick_device():
    """Risolve VOICE_MIC per nome, non per indice: gli indici slittano quando
    si connettono cuffie bluetooth o il telefono. Fra i device che
    corrispondono prova le host API piu' compatibili per prime, perche' WASAPI
    e WDM-KS spesso rifiutano i 16 kHz."""
    want = os.environ.get("VOICE_MIC", MIC_NAME)
    if want.strip().lstrip("-").isdigit():
        return int(want)

    apis = sd.query_hostapis()
    rank = {"MME": 0, "Windows DirectSound": 1, "Windows WASAPI": 2, "Windows WDM-KS": 3}
    cands = [
        (rank.get(apis[d["hostapi"]]["name"], 9), i)
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0 and want.lower() in d["name"].lower()
    ]
    for _, i in sorted(cands):
        try:
            with sd.InputStream(device=i, samplerate=SR, channels=1,
                                dtype="float32", blocksize=BLOCK):
                pass
            return i
        except Exception:
            continue
    return None  # default di sistema


def record():
    """Registra fino al silenzio. Ritorna l'audio come float32 mono 16 kHz."""
    kwargs = {"samplerate": SR, "channels": 1, "dtype": "float32",
              "blocksize": BLOCK, "callback": on_audio}
    dev = pick_device()
    if dev is not None:
        kwargs["device"] = dev

    partial_text = ""
    partial_lock = threading.Lock()
    partial_busy = threading.Event()

    def compute_partial(snapshot):
        nonlocal partial_text
        try:
            txt = run_whisper(snapshot, "transcribe")
            if txt:
                with partial_lock:
                    partial_text = txt
                set_state(text=txt)
        except Exception:
            pass
        finally:
            partial_busy.clear()

    with sd.InputStream(**kwargs):
        t0 = time.time()
        speech_started = False
        speech_time = 0.0
        silence_for = 0.0
        last_partial = 0.0
        last_vad = 0.0

        while True:
            try:
                block = audio_q.get(timeout=0.5)
            except queue.Empty:
                if time.time() - t0 > MAX_SEC:
                    break
                continue

            frames.append(block)
            now = time.time()
            elapsed = now - t0
            rms = float(np.sqrt(np.mean(block ** 2)) + 1e-9)

            if now - last_vad > VAD_EVERY:
                last_vad = now
                buf = np.concatenate(frames).astype(np.float32)
                spans = speech_spans(buf)
                if spans:
                    speech_started = True
                    speech_time = sum(s["end"] - s["start"] for s in spans) / SR
                    silence_for = (buf.size - spans[-1]["end"]) / SR
                else:
                    silence_for = buf.size / SR

            if (_model is not None and speech_started
                    and now - last_partial > PARTIAL_EVERY
                    and not partial_busy.is_set()):
                last_partial = now
                partial_busy.set()
                snap = np.concatenate(frames).astype(np.float32)
                threading.Thread(target=compute_partial, args=(snap,), daemon=True).start()

            phase = "ascolto" if speech_started else (
                "modello" if _model is None and _model_err is None else "ascolto")
            set_state(level=rms, elapsed=elapsed, phase=phase)

            if speech_started and speech_time > MIN_SEC and silence_for > HANG_SEC:
                break
            if not speech_started and elapsed > WAIT_SEC:
                break
            if elapsed > MAX_SEC:
                break

    if not speech_started or not frames:
        return np.zeros(0, np.float32)
    return np.concatenate(frames).astype(np.float32)


def load_wav(path):
    """Solo per test/debug: rigioca un wav mono 16-bit al posto del microfono."""
    import wave

    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1 or w.getframerate() != SR:
            raise ValueError(f"serve un wav mono 16-bit a {SR} Hz")
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return pcm.astype(np.float32) / 32768.0


def translate(audio):
    """Passaggio finale: ritorna il testo inglese, o un messaggio fra [] ."""
    if audio.size < SR * 0.3:
        return "[nessun parlato rilevato]"
    set_state(phase="traduzione", text="")
    _model_ready.wait(timeout=180)
    if _model is None:
        return f"[modello non caricato: {_model_err}]"
    try:
        text = run_whisper(audio, TASK)
    except Exception as e:
        return f"[errore trascrizione: {e}]"
    return text or "[nessun parlato rilevato]"


def main():
    # Non avviare mai una registrazione per sbaglio: argomenti non riconosciuti
    # devono fallire, non aprire il microfono.
    args = sys.argv[1:]
    if args and args[0] != "--wav":
        print(f"[argomento non riconosciuto: {args[0]} - uso: dictate.py [--wav FILE]]")
        return

    if args and args[0] == "--wav":
        try:
            audio = load_wav(args[1])
        except Exception as e:
            print(f"[errore lettura wav: {e}]")
            return
        print(translate(audio))
        return

    result = {}

    def worker():
        try:
            result["audio"] = record()
        except Exception as e:
            result["error"] = f"[errore microfono: {e}]"
        finally:
            # la traduzione avviene qui cosi' l'overlay resta visibile e puo'
            # mostrare la fase finale prima di chiudersi
            if "error" not in result:
                result["text"] = translate(result.get("audio", np.zeros(0, np.float32)))
            set_state(done=True)

    ui = None
    if not NO_UI:
        try:
            ui = Overlay()
        except Exception:
            ui = None

    t = threading.Thread(target=worker, daemon=True)
    t.start()

    if ui is not None:
        ui.run_until_done()
        ui.close()
    else:
        console = Console()
        while not get_state()["done"]:
            console.refresh(get_state())
            time.sleep(0.08)
        console.clear()

    t.join(timeout=200)
    print(result.get("error") or result.get("text") or "[nessun parlato rilevato]")


def _exit_now(code=0):
    """I thread nativi di ctranslate2 fanno crashare il teardown del processo su
    Windows (0xC0000409), dopo che l'output e' gia' stato prodotto. Svuotiamo
    stdout e uccidiamo il processo prima che la fase di shutdown parta, cosi'
    l'exit code resta pulito e la skill non vede un errore."""
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes

            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            k32.TerminateProcess(k32.GetCurrentProcess(), code)
        except Exception:
            pass
    os._exit(code)


if __name__ == "__main__":
    main()
    _exit_now(0)
