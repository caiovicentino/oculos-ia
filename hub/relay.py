#!/usr/bin/env python3
"""Hub dos Óculos IA — ponte entre o firmware (ESP32-S3) e um agente de IA que fala com o usuário.

Recebe os eventos do firmware de bancada e coordena câmera, voz e alertas:
  serial  (padrão)  lê a USB CDC da ESP32-S3 (TEL / EVENT / IMG_BEGIN..IMG_END).
  http              sobe um servidor HTTP na porta 8787 (todas as interfaces) para o firmware Wi-Fi e a página /phone:
                    POST /event (JSON), POST /snapshot (JPEG), POST /look, POST /voice/listen,
                    POST /say (áudio pronto do agente), GET /status, GET /latest.jpg, GET /phone.

Quando chega EVENT com zone PARE, AVISO ou FALHA (com cooldown), o hub:
  1. pede uma foto à câmera ('c' pela serial) e salva out/snap-<ts>.jpg (e out/latest.jpg);
  2. registra o evento em out/events.jsonl;
  3. se a ponte estiver configurada, chama a rotina do agente com o evento + caminho da foto.
     O agente devolve a fala pronta fazendo POST /say {event_id, zone, text, audio_path}.
Sem ponte configurada, o hub funciona local (--no-trigger): alertas pelos clipes em voice/, comandos
locais por voz e /say manual. O token da ponte, se houver, vem de variável de ambiente ou arquivo em
runtime e nunca entra no código nem no firmware.

Uso:
  python3 relay.py                 # escuta a placa na USB (precisa de pyserial)
  python3 relay.py --no-trigger    # só registra (dry-run, sem agente)
  python3 relay.py --simulate '{"test":true,"zone":"PARE","distance_cm":38}'
"""
import argparse
import datetime as dt
import glob
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import wave
from array import array
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
try:  # camada rápida opcional (Jev via Vercel AI Gateway); sem chave/config fica desligada
    from jev_client import JevClient, classify_glasses, state_text as jev_state_text, phrase_for_zone as jev_phrase_for_zone
except Exception:  # noqa: BLE001
    JevClient = None

def _env_or_file(name):
    """Lê uma variável de ambiente ou, se vazia, o arquivo indicado em <NAME>_FILE."""
    v = (os.environ.get(name) or "").strip()
    if v:
        return v
    path = (os.environ.get(name + "_FILE") or "").strip()
    if path and os.path.exists(path):
        try:
            with open(path) as f:
                return f.read().strip()
        except OSError:
            return ""
    return ""


# ---- Ponte opcional com um agente de IA (quem decide e gera a fala via POST /say) ----
# OCULOS_BRIDGE_URL + OCULOS_BRIDGE_AGENT_ID + OCULOS_BRIDGE_ROUTINE_ID montam a URL:
#   {URL}/v1/agents/{AGENT_ID}/routines/{ROUTINE_ID}/run   (POST {"payload": "<json>"})
# OCULOS_BRIDGE_TOKEN, se existir, vai como Authorization: Bearer <token>.
# Qualquer serviço HTTP que aceite esse POST e depois chame POST /say no hub serve como cérebro.
BRIDGE_URL = _env_or_file("OCULOS_BRIDGE_URL").rstrip("/")
BRIDGE_TOKEN = _env_or_file("OCULOS_BRIDGE_TOKEN")
AGENT_ID = (os.environ.get("OCULOS_BRIDGE_AGENT_ID") or "").strip()
ROUTINE_ID = (os.environ.get("OCULOS_BRIDGE_ROUTINE_ID") or "").strip()
TRIGGER_ZONES = {"PARE": 8.0, "AVISO": 45.0, "FALHA": 10.0}  # cooldown em segundos
# AVISO é só cortesia (obstáculo a 60–150 cm): não pode cortar resposta ao usuário nem chamar o agente à toa.
# Só chama o agente de novo se: o obstáculo mudou de distância ≥ AVISO_CHANGE_CM; ou houve caminho LIVRE contínuo
# por AVISO_CLEAR_SECONDS (30 s — com o obstáculo parado o sonar perde o eco por até ~15 s e dava falso "caminho
# livre"; 3 s rearmava à toa); ou o sensor passou por um PARE real (obstáculo bem perto).
AVISO_CHANGE_CM = 20.0
AVISO_CLEAR_SECONDS = 30.0
# Se o agente não responder, fala o clipe local. Medido em bancada: uma volta completa pela nuvem leva ~15–25 s
# para olhar/gerar o áudio e devolver por /say; por isso OLHAR/VOZ esperam mais (PARE/FALHA/AVISO seguem rápidos).
# PARE e FALHA são LOCAIS e IMEDIATOS também no modo --agent-voice: o clipe de segurança fala na hora
# (prioridade 3) e só o PARE chama o agente, UMA vez por obstáculo, para complementar com o contexto visual.
# O PARE só é aceito se a leitura persistir ~200 ms (3 quadros TEL de 60 ms); um pico isolado de 3–10 cm
# (eco da mesa/fios) é descartado como transitório — antes ele disparava "Pare! Obstáculo muito perto" e
# rearmava o AVISO a cada ~2 min com o óculos parado na mesa.
PARE_MIN_CM = 3.0             # abaixo disso é eco curto (crosstalk), igual ao firmware
PARE_CONFIRM_WINDOW = 0.45    # janela máxima para confirmar persistência (s)
PARE_CONFIRM_FRAMES = 3       # quadros TEL em PARE (~180 ms a 17 Hz) para confirmar
PARE_CLEAR_SECONDS = 2.0      # ficar fora de PARE por isso encerra o "encontro" (novo obstáculo depois)
PARE_REPEAT_SECONDS = 4.0     # espaçamento mínimo entre lembretes do mesmo PARE
PARE_MAX_REPEATS = 2          # no máximo 2 lembretes extras; depois só volta a falar se ficar ≥10 cm mais perto
PARE_CLOSER_CM = 10.0
PARE_AGENT_MAX_AGE = 30.0     # resposta do agente para PARE só toca se for do obstáculo atual e recente
PARE_FAR_CONFIRM_CM = 20.0     # PARE ≥20 cm é obstáculo real (não eco de mesa 3–12 cm): confirma com 1 quadro TEL
AVISO_MIN_GAP = 8.0            # intervalo mínimo entre AVISOs automáticos (eco oscilando não pode tagarelar)
DIST_SMOOTH_WINDOW = 0.9       # mediana da telemetria recente da mesma zona para falar a distância
AGENT_FALLBACK_DELAY = {"PARE": 6.0, "FALHA": 8.0, "AVISO": 10.0, "OLHAR": 35.0, "VOZ": 45.0}  # PARE/FALHA não usam mais o timer (falam na hora)

VOICE_PHOTO_WAIT = 2.0  # em VOZ: espera a foto fresca da câmera por no máximo isso; depois responde sem foto
HERE = os.path.dirname(os.path.abspath(__file__))
# Clipes de voz dos alertas (voz neural pt-BR, gerados offline com o runtime Supertonic/sherpa-onnx e
# normalizados com ffmpeg). O `say` (Luciana, macOS) é só fallback se faltar o WAV.
VOICE_DIR = os.path.join(HERE, "voice")
ZONE_CLIP = {"PARE": "pare.wav", "AVISO": "aviso.wav", "FALHA": "falha.wav"}
CLIP_TEXTS = {"pare.wav": "Pare! Obstáculo muito perto.", "aviso.wav": "Atenção. Obstáculo à frente.",
              "falha.wav": "Atenção! Sensor sem leitura. Cuidado.", "sem_sinal.wav": "Atenção! Sem conexão com o sensor.",
              "reconectado.wav": "Conexão restabelecida.",
              "limitado.wav": "Não consegui olhar agora: o limite de acionamentos do agente foi atingido. Tente de novo em alguns minutos.",
              "voz_falhou.wav": "Não consegui responder agora. Tente falar de novo em alguns minutos."}
# Modo conversa: reconhecimento local grátis com NVIDIA Parakeet TDT 0.6B v3 (int8, sherpa-onnx) via
# tools/parakeet_transcribe.mjs; o whisper.cpp (ggml-small) fica só como reserva quando o Parakeet devolve vazio
# ou não está instalado. Veja hub/README.md para as variáveis de ambiente do runtime e dos modelos.
NODE_BIN = os.environ.get("GLASSES_NODE_BIN") or shutil.which("node") or "node"
PARAKEET_SCRIPT = os.path.join(HERE, "tools", "parakeet_transcribe.mjs")
TTS_SCRIPT = os.path.join(HERE, "tools", "supertonic_tts.mjs")  # voz local offline (Supertonic) para comandos rápidos
WHISPER_BIN = os.environ.get("GLASSES_WHISPER_BIN") or shutil.which("whisper-cli") or "whisper-cli"
WHISPER_MODEL = (os.environ.get("GLASSES_WHISPER_MODEL")
                 or os.path.join(os.path.expanduser("~"), ".cache", "oculos-ia", "ggml-small.bin"))
SOX_BIN = os.environ.get("GLASSES_SOX_BIN") or shutil.which("sox") or "sox"
VOICE_INPUT = os.environ.get("GLASSES_VOICE_INPUT") or "default"  # dispositivo CoreAudio de entrada (default = microfone do sistema)
VOICE_RATE = 16000
ASR_GAIN_DB = float(os.environ.get("GLASSES_ASR_GAIN_DB") or "18")  # ganho digital antes do reconhecedor (microfone fraco ganha volume)


def now_iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def dist_ptbr(cm):
    """38.2 -> '38 centímetros'; 129.4 -> '1 metro e 29 centímetros'."""
    if cm is None:
        return None
    total = int(round(cm))
    if total < 100:
        return f"{total} centímetros"
    m, c = divmod(total, 100)
    metro = f"{m} metro" + ("s" if m > 1 else "")
    return metro if c == 0 else f"{metro} e {c} centímetros"


def normalize_voice_text(text):
    """Minúsculas, sem acento, só letras/números/espaços — para casar comandos falados com tolerância."""
    s = unicodedata.normalize("NFD", text or "").encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return " ".join(s.split())


def match_voice_command(text):
    """Comandos locais reconhecidos por texto (instantâneos, sem nuvem nem cota). Devolve o intent ou None.

    Tudo o que não casar aqui segue para o agente (pergunta aberta). A ordem importa: 'o que tem na minha
    frente' é OLHAR (câmera), enquanto 'qual a distância' é o sonar.
    """
    s = normalize_voice_text(text)
    if not s:
        return None
    if re.search(r"\b(silencio|fica quieto|fique quieto|calar a boca|cala a boca|cala boca|para de falar|pare de falar|pode parar de falar|chega de falar|para com isso|desliga o som|desligue o som|muta o som|fica mudo|fique mudo)\b", s):
        return "silenciar"
    if re.search(r"\b(modo (parado|sentado|trabalho|mesa|estudo|pausa)|estou (sentado|parado|trabalhando|estudando)|pausar (os )?avisos|para de avisar|desliga os avisos|desligar os avisos)\b", s):
        return "modo_parado"
    if re.search(r"\b(modo (andando|locomocao|caminhando|rua|normal|ativo)|estou (andando|caminhando|em movimento)|vamos (andar|caminhar)|ligar (os )?avisos|liga os avisos)\b", s):
        return "modo_andando"
    if re.search(r"\b(ta ouvindo|esta ouvindo|to ouvindo|ta me ouvindo|esta me ouvindo|to me ouvindo|voce ta me ouvindo|voce esta me ouvindo|consegue me ouvir|consegue ouvir|consegue ouvir me|me ouve|me escuta|tá escutando|ta escutando|esta escutando|to escutando|teste de voz|testando o microfone|microfone funcionando|ta funcionando|me ouviu|voce me ouve)\b", s):
        return "ping"
    if s in {"ajuda", "me ajuda", "me ajude", "help"} or re.search(r"\b(o que voce pode fazer|o que voce sabe fazer|quais sao os comandos|quais os comandos|quais comandos|comandos de voz|como voce funciona)\b", s):
        return "ajuda"
    if s in {"repetir", "repete", "repita", "repete isso", "repita isso", "pode repetir", "fala de novo", "fale de novo", "diz de novo", "diga de novo", "o que voce disse", "o que falou"} or re.search(r"\b(repetir|repete|repita|repete isso|repita isso|pode repetir|o que voce disse|o que voce falou|fala de novo|fale de novo|diz de novo|diga de novo)\b", s):
        return "repetir"
    if re.search(r"\b(que horas sao|que hora e|que horas e|me diga as horas|me fala as horas|me fale as horas|qual a hora|qual e a hora|horas agora|pode me dizer as horas)\b", s):
        return "hora"
    if re.search(r"\b(qual a distancia|qual e a distancia|a que distancia|quanto tem a frente|quanto tem na frente|tem alguma coisa na frente|tem algo na frente|tem algum obstaculo|tem obstaculo|tem algo perto|tem alguma coisa perto|distancia do obstaculo|o que o sensor esta vendo|o que o sensor ve|o que tem perto de mim|tem algo a frente|tem alguma coisa a frente|mede a distancia|medir distancia)\b", s):
        return "distancia"
    if re.search(r"\b(olhar agora|olha agora|olhe agora|olhar pra mim|olha pra mim|olha aqui|olhe aqui|ver agora|ve agora|veja agora|quero ver|tira uma foto|tirar uma foto|tira foto|tirar foto|bater uma foto|bater foto|foto agora|mostra o que tem|mostre o que tem|mostra pra mim|mostre pra mim|me mostra|me mostre|descreva a cena|descreve a cena|descreva o ambiente|descreve o ambiente|descreva o que|descreve o que|o que tem na minha frente|o que tem a minha frente|o que tem na minha frente agora|o que esta na minha frente|o que esta a minha frente|o que tem na frente|o que tem a frente|o que tem aqui|o que tem aqui na frente|o que e isso|o que e aquilo|o que sao essas coisas|o que tem ai|o que voce esta vendo|o que voce ve|descreva|descreve)\b", s):
        return "olhar"
    # variações naturais: "você consegue ver a câmera?", "consegue enxergar?", "o que é que tem agora na frente aqui?"
    if re.search(r"\b(voce consegue ver|consegue ver|consegue enxergar|voce consegue enxergar|consegue olhar|pode olhar|pode ver|pode enxergar|da para ver|da pra ver|usa a camera|use a camera|ver a camera|olha a camera|olhe a camera|olhar a camera)\b", s):
        return "olhar"
    if re.search(r"\bo que (e que )?(tem|esta|ha)\b.*\b(minha frente|na frente|a frente|aqui|isso|aquilo)\b", s):
        return "olhar"
    return None


def wav_seconds(path):
    """Duração em segundos de um WAV (para saber quanto tempo o microfone deve ficar mudo durante a fala)."""
    try:
        with wave.open(path, "rb") as w:
            rate = w.getframerate()
            return w.getnframes() / float(rate) if rate else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def rotate_filter(rotate):
    """Filtro ffmpeg para endireitar a câmera. A OV5640 está montada de cabeça para baixo nos óculos: 180°."""
    rotate = int(rotate or 0) % 360
    if rotate == 180:
        return "hflip,vflip"
    if rotate == 90:   # horário
        return "transpose=1"
    if rotate == 270:  # anti-horário
        return "transpose=2"
    return ""


def process_snapshot(src, dst, rotate=180, enhance=True):
    """Rotaciona (e opcionalmente clareia) o JPEG da câmera em dst. Se falhar, mantém o original."""
    vf = rotate_filter(rotate)
    if enhance:
        # A OV5640 em luz baixa entrega a cena escura e arroxeada; gamma/contraste ajudam a visão a enxergar.
        eq = "eq=gamma=1.45:contrast=1.08:brightness=0.02:saturation=0.65"
        vf = (vf + "," + eq) if vf else eq
    if not vf:
        return False
    tmp = dst + ".rot.jpg"
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-vf", vf, "-q:v", "3", tmp],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=8)
        if r.returncode != 0 or not os.path.exists(tmp) or os.path.getsize(tmp) < 100:
            raise RuntimeError((r.stderr or b"").decode("utf-8", "replace")[-200:] or f"exit {r.returncode}")
        os.replace(tmp, dst)
        return True
    except Exception:  # noqa: BLE001
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


class VisionOracle:
    """Classificador de cena local (Apple Vision, offline) usado só para CONFIRMAR AVISO.

    Heurística conservadora: se os rótulos principais disserem teto/céu/chão/janela/cortina (sem pessoa),
    o AVISO é suprimido; qualquer outra coisa — ou erro/timeout — confirma e o alerta é falado.
    PARE e FALHA nunca passam por aqui: falam direto.
    """

    NEGATIVE = {"ceiling", "sky", "floor", "window", "curtain", "blind", "lampshade", "light"}
    PERSON = {"person", "people", "adult", "hand", "arm", "finger"}

    def __init__(self, hub):
        self.hub = hub
        self.bin = os.environ.get("GLASSES_VISION_BIN") or os.path.join(HERE, "tools", "vision_check")  # swiftc -O tools/vision_check.swift -o tools/vision_check

    def analyze(self, path):
        if not os.path.exists(self.bin):
            return None
        try:
            out = subprocess.run([self.bin, path], capture_output=True, text=True, timeout=2.5)
            data = json.loads(out.stdout.strip().splitlines()[-1])
            if not data.get("ok"):
                return None
            return [(x["label"], float(x["confidence"])) for x in data.get("labels", [])]
        except Exception as e:  # noqa: BLE001
            self.hub.log(f"VISAO erro: {e!r}")
            return None

    def confirm(self, path):
        """Devolve (confirmado: bool, motivo: str). Falha da visão => confirmado (fail-safe)."""
        top = self.analyze(path)
        if top is None:
            return True, "visão indisponível → alerta por segurança"
        top = top[:6]
        names = [n for n, _ in top[:3]]
        desc = ", ".join(f"{n} {c:.2f}" for n, c in top[:3])
        if any(n in self.NEGATIVE for n in names) and not any(n in self.PERSON for n in names):
            return False, desc
        return True, desc


class Voice:
    """Fala os alertas no Mac (say) e transmite para celulares conectados em /phone (SSE)."""

    # PARE e FALHA repetem enquanto durar; AVISO fala só ao entrar (evita tagarelar à toa)
    INTERVAL = {"PARE": 3.0, "AVISO": None, "FALHA": 4.5}
    PRIORITY_SAFETY = 3
    PRIORITY_CHAT = 2
    PRIORITY_ADVISORY = 1
    AUDIO_START_MARGIN = 0.35  # atraso de rede/buffer do celular até o som começar
    DEFERRED_TTL = {"AVISO": 20.0}  # aviso adiado que esperou demais é descartado
    DEFERRED_TTL_DEFAULT = 45.0

    def __init__(self, hub, mac=True):
        self.hub = hub
        self.mac = mac
        self.lock = threading.Lock()
        self.subs = []
        self._sub_cids = {}   # fila SSE -> id da página (/phone?cid=...); curl/testes não têm cid
        self.active_cid = None  # só a página mais recente toca o áudio; evita voz dobrada com duas páginas abertas
        self.last_zone = "LIVRE"
        self.last_emit = 0.0
        self.proc = None
        self.pending_aviso = None  # alerta AVISO aguardando confirmação visual (modo --vision-gate)
        # ---- arbitragem de áudio (quem pode interromper quem) ----
        # 3 = segurança (PARE/FALHA/SEM_SINAL): interrompe qualquer coisa, sempre.
        # 2 = conversa (VOZ/OLHAR/comandos/OK): interrompe AVISO; nunca é cortada por AVISO.
        # 1 = cortesia (AVISO): só fala quando ninguém está falando; se chegar no meio de uma resposta, espera acabar.
        self.play_lock = threading.RLock()
        self._active = None     # {"token","priority","zone","event_id","until","started"} do que está tocando
        self._deferred = None   # {"priority","alert","expires"} esperando a vez
        self._token = 0
        self._end_timer = None
        self.vision = VisionOracle(hub)
        self._vision_override = None  # testes: None = usa VisionOracle
        self._last_noise_log = 0.0
        self._last_noise_ev_log = 0.0

    def subscribe(self, cid=None):
        q = queue.Queue(maxsize=100)
        old = None
        with self.lock:
            self.subs.append(q)
            if cid:
                self._sub_cids[q] = cid
                old = self.active_cid
                self.active_cid = cid
        if cid and old and old != cid:
            # uma página nova assumiu o áudio: manda a anterior parar de tocar (evita duas vozes juntas)
            self.broadcast({"type": "cmd", "action": "stop_audio", "ts": now_iso(), "target": old})
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.subs:
                self.subs.remove(q)
            cid = self._sub_cids.pop(q, None)
            if cid and self.active_cid == cid:
                remaining = [c for c in self._sub_cids.values() if c]
                self.active_cid = remaining[-1] if remaining else None

    def has_audio_clients(self):
        """Há uma página /phone de verdade conectada (com cid) que toca o áudio?"""
        with self.lock:
            return any(bool(c) for c in self._sub_cids.values())

    def broadcast(self, alert):
        # Modo conversa: enquanto QUALQUER alerta toca (no Mac e/ou no celular), o microfone fica mudo
        # para não transcrever a própria voz; quando chega a resposta falada de uma pergunta (VOZ), volta a ouvir.
        listener = getattr(self.hub, "voice_listener", None)
        if listener is not None and isinstance(alert, dict) and alert.get("type") == "alert":
            try:
                listener.on_alert(alert, self.hub.audio_duration(alert))
            except Exception as e:  # noqa: BLE001
                self.hub.log(f"VOZ listener on_alert erro: {e!r}")
        with self.lock:
            subs = list(self.subs)
            active = self.active_cid
            cids = dict(self._sub_cids)
        for q in subs:
            msg = alert
            if isinstance(alert, dict) and alert.get("type") in ("alert", "cmd"):
                cid = cids.get(q)
                if not cid:
                    continue  # conexão sem cid (curl de depuração ou página antiga em cache): não toca áudio
                if "target" not in alert and active is not None:
                    msg = dict(alert)
                    msg["target"] = active  # só a página ativa toca; as outras ignoram o áudio
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass

    @staticmethod
    def make_alert(zone, cm):
        # abaixo de 5 cm a leitura do HC-SR04 vira ruído ("0 centímetros"): usa a frase genérica
        d = dist_ptbr(cm) if (cm is not None and cm >= 5.0) else None
        if zone == "PARE":
            text = f"Pare! Obstáculo a {d}." if d else "Pare! Obstáculo muito perto."
        elif zone == "AVISO":
            text = f"Atenção. Obstáculo à frente, a {d}." if d else "Atenção. Obstáculo à frente."
        elif zone == "FALHA":
            text = "Atenção! Sensor sem leitura. Cuidado."
        else:
            text = "Caminho livre."
        clip = ZONE_CLIP.get(zone)
        return {"type": "alert", "ts": now_iso(), "epoch": time.time(), "zone": zone, "distance_cm": cm, "text": text,
                "clip": ("/voice/" + clip) if clip else None}

    def alert_external(self, text, zone="SEM_SINAL", clip=None):
        alert = {"type": "alert", "ts": now_iso(), "epoch": time.time(), "zone": zone, "distance_cm": None, "text": text,
                 "clip": ("/voice/" + clip) if clip else None}
        self.hub.log("VOZ " + json.dumps(alert, ensure_ascii=False))
        self.broadcast(alert)
        self.speak_mac(text, clip=clip)

    def resolve_clip_path(self, clip):
        if not clip:
            return None
        if clip.startswith("/voice-agent/"):  # URL do SSE, não caminho absoluto do sistema
            return os.path.join(self.hub.agent_dir, os.path.basename(clip))
        if clip.startswith("/voice/"):
            return os.path.join(VOICE_DIR, os.path.basename(clip))
        if os.path.isabs(clip):
            return clip
        return os.path.join(VOICE_DIR, os.path.basename(clip))

    def speak_mac(self, text, clip=None):
        """Toca o clipe/áudio no Mac (afplay); se faltar o clipe, cai para o say/Luciana.
        Se há uma página /phone conectada (que toca o SSE), NÃO toca no Mac — senão a voz fica dobrada."""
        if not self.mac:
            return
        try:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
            if self.has_audio_clients():
                return  # a página ativa toca o áudio; o Mac fica em silêncio
            path = self.resolve_clip_path(clip)
            if path and os.path.exists(path):
                self.proc = subprocess.Popen(["afplay", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                self.proc = subprocess.Popen(["say", "-v", "Luciana", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:  # noqa: BLE001
            self.hub.log(f"VOZ mac erro: {e!r}")

    @classmethod
    def priority_of(cls, alert):
        zone = (alert or {}).get("zone")
        if zone in ("PARE", "FALHA", "SEM_SINAL"):
            return cls.PRIORITY_SAFETY
        if zone == "AVISO":
            return cls.PRIORITY_ADVISORY
        return cls.PRIORITY_CHAT

    def is_playing(self, now=None):
        """Há áudio tocando (ou dentro da margem estimada de duração)?"""
        now = time.time() if now is None else now
        with self.play_lock:
            cur = self._active
            return cur is not None and now < cur["until"]

    def pending_deferred(self):
        with self.play_lock:
            return dict(self._deferred) if self._deferred else None

    def _start_locked(self, alert, prio, duration):
        """Marca o alerta como o áudio ativo e agenda o fim estimado (chamador segura play_lock)."""
        self._token += 1
        token = self._token
        now = time.time()
        delay = (duration + self.AUDIO_START_MARGIN) if duration > 0 else 0.0
        self._active = {"token": token, "priority": prio, "zone": alert.get("zone"), "event_id": alert.get("event_id"),
                        "clip": alert.get("clip"), "text": alert.get("text"), "started": now, "until": now + delay}
        if self._end_timer is not None:
            try:
                self._end_timer.cancel()
            except Exception:  # noqa: BLE001
                pass
            self._end_timer = None
        if delay > 0:
            t = threading.Timer(delay + 0.05, self._finish, args=(token,))
            t.daemon = True
            self._end_timer = t
            t.start()

    def _finish(self, token):
        """Fim estimado do áudio ativo: libera a vez e, se havia algo adiado e ainda válido, fala agora."""
        nxt = None
        with self.play_lock:
            cur = self._active
            if cur is None or cur["token"] != token:
                return  # foi substituído/prorrogado/cancelado
            self._active = None
            if self._end_timer is not None:
                try:
                    self._end_timer.cancel()
                except Exception:  # noqa: BLE001
                    pass
                self._end_timer = None
            d = self._deferred
            self._deferred = None
            if d is not None and time.time() <= d["expires"]:
                nxt = d
                self._start_locked(d["alert"], d["priority"], self.hub.audio_duration(d["alert"]))
        if nxt is None:
            return
        alert = nxt["alert"]
        self.hub.log("VOZ fala adiada agora: %s — %s" % (alert.get("zone"), alert.get("text") or alert.get("clip")))
        self._play(alert)

    def _play(self, alert):
        """Toca de fato: log, SSE (celular) e Mac (se não houver página ativa)."""
        self.hub.log("VOZ " + json.dumps(alert, ensure_ascii=False))
        self.broadcast(alert)
        self.speak_mac(alert["text"], clip=alert.get("clip"))

    def emit(self, alert):
        """Porta única de todo áudio falado. Devolve True se tocou agora, False se adiou ou ignorou."""
        if not isinstance(alert, dict) or alert.get("type") != "alert":
            self.hub.log("VOZ " + json.dumps(alert, ensure_ascii=False))
            self.broadcast(alert)
            return False
        prio = self.priority_of(alert)
        now = time.time()
        has_audio = bool(alert.get("clip") or alert.get("text"))
        duration = self.hub.audio_duration(alert) if has_audio else 0.0
        with self.play_lock:
            cur = self._active
            busy = cur is not None and now < cur["until"]
            if busy and prio < cur["priority"]:
                ttl = self.DEFERRED_TTL.get(alert.get("zone"), self.DEFERRED_TTL_DEFAULT)
                old = self._deferred
                if old is None or prio >= old["priority"]:
                    self._deferred = {"priority": prio, "alert": dict(alert), "expires": now + ttl}
                self.hub.log("VOZ %s adiado: %s (prio %d) está falando (faltam %.1fs); não interrompe" % (
                    alert.get("zone"), cur["zone"], cur["priority"], max(0.0, cur["until"] - now)))
                return False
            # pode tocar (prioridade maior, ou mesma prioridade: a fala mais nova substitui a anterior)
            if self._deferred is not None and self._deferred["priority"] < prio:
                self._deferred = None  # o que esperava perdeu o sentido (ex.: AVISO adiado quando chega PARE/resposta)
            self._start_locked(alert, prio, duration)
        self._play(alert)
        return True

    def cancel_current(self):
        """Silêncio: cancela o áudio ativo, o adiado e o timer de fim."""
        with self.play_lock:
            self._token += 1
            self._active = None
            self._deferred = None
            if self._end_timer is not None:
                try:
                    self._end_timer.cancel()
                except Exception:  # noqa: BLE001
                    pass
                self._end_timer = None

    def _emit(self, alert):
        return self.emit(alert)

    def _aviso_timeout(self, alert):
        if self.pending_aviso is not None and self.pending_aviso.get("alert") is alert:
            self.pending_aviso = None
            self.hub.log("AVISO sem foto/resposta da visão a tempo → fala por segurança")
            self._emit(alert)

    def resolve_aviso(self, ev, path):
        """Chamado pelo hub quando chega a foto fresca de um EVENT AVISO (modo --vision-gate)."""
        if not self.hub.vision_gate or self.pending_aviso is None:
            return
        p = self.pending_aviso
        self.pending_aviso = None
        oracle = self._vision_override or self.vision.confirm
        ok, reason = oracle(path)
        if ok:
            self.hub.log(f"AVISO confirmado pela visão ({reason})")
            self._emit(p["alert"])
        else:
            self.hub.log(f"AVISO suprimido pela visão ({reason})")
            with self.hub.lock:
                self.hub.state["last_vision_denied"] = {"ts": now_iso(), "reason": reason, "distance_cm": p["alert"].get("distance_cm")}
            self.broadcast({"type": "state", "ts": now_iso(), "epoch": time.time(), "zone": "LIVRE", "distance_cm": None, "text": ""})

    def on_telemetry(self, kv):
        zone = kv.get("zone")
        if zone not in ("PARE", "AVISO", "FALHA", "LIVRE"):
            return
        now = time.time()
        try:
            cm_now = float(kv.get("med")) if kv.get("med") not in (None, "-") else None
        except ValueError:
            cm_now = None
        # O HC-SR04 não mede abaixo de ~2 cm: PARE com 0,0–0,3 cm é eco curto espúrio (crosstalk),
        # comum quando os fios ficam juntos na haste. Ignora sem falar nem mudar a zona.
        if zone == "PARE" and cm_now is not None and cm_now < 3.0:
            if now - self._last_noise_log > 5.0:
                self._last_noise_log = now
                self.hub.log(f"PARE ignorado: leitura {cm_now:.1f} cm < 3 cm (eco curto/crosstalk, não é obstáculo)")
            return
        if self.hub.agent_voice:
            # Modo agente: quem decide e gera o áudio é o agente/LLM (POST /say). Aqui só atualizamos
            # a tela do celular quando volta a LIVRE; o fallback local cuida de emergência se o agente não responder.
            changed = zone != self.last_zone
            self.last_zone = zone
            if zone == "LIVRE" and changed:
                self.broadcast({"type": "state", "ts": now_iso(), "epoch": now, "zone": "LIVRE", "distance_cm": None, "text": ""})
            return
        changed = zone != self.last_zone
        if changed:
            self.last_zone = zone
            self.last_emit = 0.0
            if zone != "AVISO":
                self.pending_aviso = None  # PARE/FALHA/LIVRE cancelam AVISO pendente
        if zone == "LIVRE":
            if changed:
                # estado silencioso: atualiza a tela do celular sem falar
                self.broadcast({"type": "state", "ts": now_iso(), "epoch": now, "zone": "LIVRE", "distance_cm": None, "text": ""})
            return
        interval = self.INTERVAL[zone]
        if interval is None:
            if not changed:
                return
        elif (now - self.last_emit) < interval:
            return
        self.last_emit = now
        try:
            cm = float(kv.get("med")) if kv.get("med") not in (None, "-") else None
        except ValueError:
            cm = None
        alert = self.make_alert(zone, cm)
        if zone == "AVISO" and self.hub.vision_gate:
            # não fala ainda: espera a foto do EVENT AVISO; se não vier em 3 s, fala por segurança
            self.pending_aviso = {"alert": alert, "epoch": now}
            self.hub.log("AVISO aguardando confirmação visual… " + json.dumps(alert, ensure_ascii=False))
            t = threading.Timer(3.0, self._aviso_timeout, args=(alert,))
            t.daemon = True
            t.start()
            return
        self._emit(alert)


class ParakeetWorker:
    """Reconhecimento de fala local com NVIDIA Parakeet TDT 0.6B v3 (int8, sherpa-onnx).

    Usa o addon sherpa-onnx e o modelo int8 apontados por variáveis de ambiente. Um processo Node
    persistente mantém o modelo carregado (~1,5 s uma vez) e cada fala é transcrita em ~0,15 s.
    """

    def __init__(self, hub, node_bin=None, script=None):
        self.hub = hub
        self.node_bin = node_bin or NODE_BIN
        self.script = script or PARAKEET_SCRIPT
        self.proc = None
        self.q = None
        self.lock = threading.RLock()
        self.counter = 0
        self.disabled = False
        self.last_error = None
        self.last_ms = None
        self.ready = False

    def available(self):
        return bool(self.node_bin and os.path.exists(self.node_bin) and os.path.exists(self.script))

    def _reader(self, proc, q):
        try:
            for line in proc.stdout:
                line = (line or "").strip()
                if not line:
                    continue
                try:
                    q.put(json.loads(line))
                except ValueError:
                    continue
        except Exception:  # noqa: BLE001
            pass
        finally:
            q.put({"type": "eof"})

    def _kill_locked(self):
        proc = self.proc
        self.proc = None
        self.ready = False
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=0.8)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass

    def ensure_loaded(self):
        with self.lock:
            if self.proc is not None and self.proc.poll() is None and self.ready:
                return True
            if self.disabled:
                raise RuntimeError(self.last_error or "parakeet desativado")
            if not self.available():
                self.disabled = True
                self.last_error = "runtime/runtime/modelo do Parakeet não encontrado"
                raise RuntimeError(self.last_error)
            q = queue.Queue()
            proc = subprocess.Popen([self.node_bin, self.script, "--worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, bufsize=1)
            self.proc, self.q, self.ready = proc, q, False
            threading.Thread(target=self._reader, args=(proc, q), daemon=True).start()
            try:
                msg = q.get(timeout=25)
            except queue.Empty:
                self.disabled = True
                self.last_error = "parakeet worker não respondeu em 25 s"
                self._kill_locked()
                raise RuntimeError(self.last_error)
            if not (isinstance(msg, dict) and msg.get("type") == "ready" and msg.get("ok")):
                self.disabled = True
                self.last_error = f"parakeet não carregou: {msg.get('error') if isinstance(msg, dict) else msg}"
                self._kill_locked()
                raise RuntimeError(self.last_error)
            self.ready = True
            self.hub.log("VOZ reconhecedor Parakeet pronto")
            return True

    def transcribe(self, wav_path, timeout=20):
        with self.lock:
            self.ensure_loaded()
            proc = self.proc
            self.counter += 1
            rid = str(self.counter)
            try:
                proc.stdin.write(json.dumps({"id": rid, "wav": wav_path}) + "\n")
                proc.stdin.flush()
                deadline = time.time() + timeout
                while True:
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        raise TimeoutError("parakeet timeout")
                    msg = self.q.get(timeout=remaining)
                    if isinstance(msg, dict) and msg.get("type") == "eof":
                        raise RuntimeError("parakeet worker encerrou")
                    if isinstance(msg, dict) and str(msg.get("id")) == rid:
                        if not msg.get("ok"):
                            raise RuntimeError(msg.get("error") or "erro no parakeet")
                        self.last_ms = msg.get("ms")
                        return (msg.get("text") or "").strip()
            except Exception as e:  # noqa: BLE001
                self.last_error = repr(e)
                self.disabled = True
                self._kill_locked()
                raise


class LocalTTS:
    """Voz local offline (Supertonic via sherpa-onnx) para os comandos rápidos do hub: ~1,3 s por frase, sem nuvem."""

    def __init__(self, hub, node_bin=None, script=None):
        self.hub = hub
        self.node_bin = node_bin or NODE_BIN
        self.script = script or TTS_SCRIPT
        self.lock = threading.Lock()
        self.last_ms = None

    def available(self):
        return bool(self.node_bin and os.path.exists(self.node_bin) and os.path.exists(self.script))

    def synthesize(self, text, out_path, timeout=20):
        if not self.available():
            raise RuntimeError("runtime de TTS local não encontrado")
        with self.lock:
            t0 = time.time()
            try:
                r = subprocess.run([self.node_bin, self.script, text, out_path], capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                raise RuntimeError("TTS local timeout")
            if r.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) < 100:
                raise RuntimeError(((r.stderr or "")[-250:] or f"exit {r.returncode}").strip())
            self.last_ms = int((time.time() - t0) * 1000)
            return out_path


class VoiceListener:
    """Modo conversa (mãos livres): ouve o microfone do Mac, detecta quando a pessoa fala (VAD por energia),
    transcreve localmente com whisper.cpp e manda o texto ao agente (Hub.voice_ask → rotina → POST /say).

    A entrada é trocável (--voice-input / GLASSES_VOICE_INPUT): hoje é o microfone do próprio Mac (CoreAudio via sox);
    amanhã pode ser o microfone da ESP32-S3, do iPhone ou de um fone Bluetooth, sem mexer no resto do fluxo.
    """

    BLANK = {"", "[blank_audio]", "(blank_audio)", "blank_audio", "[music]", "[música]", "(música)", "[music playing]", "[silence]", "(silêncio)", "[silêncio]"}

    def __init__(self, hub, input_device="default", model=None, whisper_bin=None, sox_bin=None,
                 frame_ms=100, onset_frames=2, min_speech_ms=350, silence_ms=900, max_utt_ms=15000,
                 pre_roll_ms=400, threshold_delta=6.0, min_threshold_db=-55.0, suppress_tail=0.7, start_grace=1.8,
                 parakeet=True, asr_gain_db=None):
        self.hub = hub
        self.input_device = input_device
        self.model = model or WHISPER_MODEL
        self.whisper_bin = whisper_bin or WHISPER_BIN
        self.sox_bin = sox_bin or SOX_BIN
        self.frame_ms = int(frame_ms)
        self.onset_frames = int(onset_frames)
        self.min_speech_ms = float(min_speech_ms)
        self.silence_ms = float(silence_ms)
        self.max_utt_ms = float(max_utt_ms)
        self.pre_roll_ms = float(pre_roll_ms)
        self.threshold_delta = float(threshold_delta)
        self.min_threshold_db = float(min_threshold_db)
        self.suppress_tail = float(suppress_tail)
        self.start_grace = float(start_grace)
        self.in_dir = os.path.join(hub.out, "voice_in")
        self.asr_dir = os.path.join(self.in_dir, "asr")
        os.makedirs(self.asr_dir, exist_ok=True)
        self.asr_gain_db = ASR_GAIN_DB if asr_gain_db is None else float(asr_gain_db)
        self.parakeet = ParakeetWorker(hub) if parakeet else None
        self.last_engine = None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._session = 0
        self.active = False
        self._thread = None
        self._proc = None
        self.state = "off"
        self.noise_db = -60.0
        self.noise_calibrated = False
        self.suppress_until = 0.0
        self.last_transcript = ""
        self.last_answer = ""
        self.last_error = None
        self._last_audio_ms = 0

    # ---------- ciclo de vida ----------
    def _alive(self, gen):
        return self.active and self._session == gen

    def start(self):
        with self._lock:
            if self.active:
                return {"ok": True, "state": self.state}
            self._session += 1
            gen = self._session
            stop = threading.Event()
            self._stop = stop
            self.active = True
            self.state = "starting"
            self.last_error = None
            if self.start_grace > 0:
                self.suppress_for(self.start_grace)  # o celular toca "Conexão restabelecida" ao ligar; não transcrever isso
            t = threading.Thread(target=self._run, args=(gen, stop), name="voice-listener", daemon=True)
            self._thread = t
            t.start()
            if self.parakeet is not None:
                threading.Thread(target=self._warm_asr, name="parakeet-warm", daemon=True).start()
        engine = "Parakeet TDT 0.6B v3 (+ whisper reserva)" if self.parakeet is not None else f"whisper ({os.path.basename(self.model)})"
        self.hub.log(f"VOZ modo conversa LIGADO (entrada={self.input_device!r}, reconhecedor={engine})")
        return {"ok": True, "state": "starting"}

    def _warm_asr(self):
        try:
            self.parakeet.ensure_loaded()
        except Exception as e:  # noqa: BLE001
            self.hub.log(f"VOZ Parakeet indisponível no início ({e!r}); whisper fica como reserva")

    def stop(self):
        with self._lock:
            was = self.active
            self.active = False
            self._session += 1  # invalida qualquer transcrição/disparo da sessão antiga
            self._stop.set()
            proc = self._proc
            t = self._thread
        if proc is not None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        if t is not None and t is not threading.current_thread():
            t.join(timeout=1.5)
        if was:
            self.hub.log("VOZ modo conversa DESLIGADO")
        self._set_state("off")
        return {"ok": True, "state": "off"}

    def suppress_for(self, seconds):
        until = time.time() + max(0.0, float(seconds))
        with self._lock:
            if until > self.suppress_until:
                self.suppress_until = until

    def on_alert(self, alert, duration):
        """Chamado por Voice.broadcast quando um alerta/áudio vai tocar: silencia o mic e retoma depois."""
        self.suppress_for(float(duration or 0.0) + self.suppress_tail)
        if alert.get("zone") == "VOZ" and self.active:
            self.last_answer = alert.get("text") or ""
            self._set_state("listening")

    def _set_state(self, state, **extra):
        with self._lock:
            self.state = state
        payload = {"type": "voice_state", "ts": now_iso(), "epoch": time.time(), "state": state, "active": bool(self.active)}
        payload.update(extra)
        with self.hub.lock:
            st = self.hub.state.get("voice") or {}
            st.update({"state": state, "active": bool(self.active), "input": self.input_device, "ts": payload["ts"]})
            if "transcript" in extra:
                st["last_transcript"] = extra["transcript"]
                st["transcript_ts"] = payload["ts"]
            if "last_answer" in extra:
                st["last_answer"] = extra["last_answer"]
            if "error" in extra:
                st["error"] = extra["error"]
            if "audio_ms" in extra:
                st["audio_ms"] = extra["audio_ms"]
            if "engine" in extra:
                st["engine"] = extra["engine"]
            self.hub.state["voice"] = st
        try:
            self.hub.voice.broadcast(payload)
        except Exception:  # noqa: BLE001
            pass

    # ---------- captura + VAD ----------
    def _run(self, gen, stop):
        try:
            if not os.path.exists(self.whisper_bin):
                raise RuntimeError(f"whisper-cli não encontrado em {self.whisper_bin}")
            if not os.path.exists(self.model):
                raise RuntimeError(f"modelo whisper não encontrado em {self.model}")
            if not os.path.exists(self.sox_bin):
                raise RuntimeError(f"sox não encontrado em {self.sox_bin}")
        except Exception as e:  # noqa: BLE001
            if stop.is_set() or not self._alive(gen):
                return
            self.last_error = str(e)
            self.hub.log(f"VOZ modo conversa indisponível: {e}")
            with self._lock:
                if self._session == gen:
                    self.active = False
            self._set_state("error", error=str(e))
            return
        self._set_state("starting")
        while not stop.is_set() and self._alive(gen):
            proc = None
            utt = None
            try:
                cmd = [self.sox_bin, "-q", "-t", "coreaudio", self.input_device, "-t", "raw", "-r", str(VOICE_RATE),
                       "-c", "1", "-e", "signed-integer", "-b", "16", "-"]
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
                with self._lock:
                    if self._session == gen and self.active:
                        self._proc = proc
                    else:
                        proc.terminate()
                        return
                self._set_state("listening")
                utt = self._capture_one(proc, stop)
            except Exception as e:  # noqa: BLE001
                if self._alive(gen):
                    self.last_error = repr(e)
                    self.hub.log(f"VOZ erro na captura: {e!r}")
            finally:
                with self._lock:
                    if self._proc is proc:
                        self._proc = None
                if proc is not None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.0)
                    except Exception:  # noqa: BLE001
                        try:
                            proc.kill()
                        except Exception:  # noqa: BLE001
                            pass
            if stop.is_set() or not self._alive(gen):
                break
            if utt is None:
                # sox morreu sem entregar fala: microfone ocupado/negado ou dispositivo mudou
                rc = proc.poll() if proc is not None else None
                self.last_error = f"microfone indisponível (sox saiu código {rc})"
                self.hub.log("VOZ " + self.last_error)
                with self._lock:
                    if self._session == gen:
                        self.active = False
                self._set_state("error", error=self.last_error)
                break
            try:
                self._handle_utterance(utt, gen)
            except Exception as e:  # noqa: BLE001
                if self._alive(gen):
                    self.last_error = repr(e)
                    self.hub.log(f"VOZ erro ao processar fala: {e!r}")
                    self._set_state("listening", error=self.last_error)
            # enquanto o agente pensa/gera o áudio, NÃO reabre o microfone (senão captura a conversa ambiente
            # ou o próprio áudio e dispara perguntas extras). Volta a ouvir quando a resposta (ou fallback) chega.
            while self._alive(gen) and self.state == "thinking" and not stop.is_set():
                stop.wait(0.1)

    def _capture_one(self, proc, stop):
        """Lê o PCM do sox até detectar uma fala completa. Devolve array('h') ou None se parar/morrer."""
        spf = VOICE_RATE * self.frame_ms // 1000
        nbytes = spf * 2
        pending = array("h")
        pre = deque(maxlen=max(1, int(self.pre_roll_ms // self.frame_ms) + 1))
        calib = []
        noise_db = self.noise_db if self.noise_calibrated else None
        above_run = 0
        hearing = False
        frames = []
        speech_ms = 0.0
        trail_ms = 0.0
        total_ms = 0.0
        saw_hearing = False
        while True:
            if stop.is_set():
                return None
            data = proc.stdout.read(nbytes)
            if not data:
                return None
            if len(data) % 2:
                data = data[:-1]
            pending.frombytes(data)
            while len(pending) >= spf:
                frame = pending[:spf]
                del pending[:spf]
                now = time.time()
                busy = (self.hub.voice.proc is not None and self.hub.voice.proc.poll() is None)
                if now < self.suppress_until or busy or self.state == "thinking":
                    # durante a fala do sistema (ou esperando o agente) o microfone é ignorado
                    if hearing:
                        hearing = False
                        frames, speech_ms, trail_ms, total_ms, above_run = [], 0.0, 0.0, 0.0, 0
                    pre.clear()
                    if saw_hearing:
                        saw_hearing = False
                        if self.active and self.state == "hearing":
                            self._set_state("listening")
                    if not self.noise_calibrated:
                        noise_db = None  # ainda nunca mediu o ruído: recalibra ao voltar a ouvir
                    continue
                acc = 0
                for x in frame:
                    acc += x * x
                rms = math.sqrt(acc / float(spf)) / 32768.0
                db = 20.0 * math.log10(rms + 1e-9)
                if not hearing:
                    pre.append(frame)
                    if noise_db is None:
                        calib.append(db)
                        if len(calib) < 6:
                            continue
                        # usa a média dos 3 quadros mais baixos: se a pessoa já começar falando, a pausa define o ruído
                        low3 = sorted(calib)[:3]
                        noise_db = sum(low3) / len(low3)
                        self.noise_db = noise_db
                        self.noise_calibrated = True
                    threshold = max(noise_db + self.threshold_delta, self.min_threshold_db)
                    low = threshold - 2.0
                    if db >= threshold:
                        above_run += 1
                        if above_run >= self.onset_frames:
                            hearing = True
                            saw_hearing = True
                            frames = list(pre)
                            total_ms = len(frames) * self.frame_ms
                            speech_ms = above_run * self.frame_ms
                            trail_ms = 0.0
                            self._set_state("hearing")
                    else:
                        if above_run == 0:
                            # ruído de fundo: média lenta só quando está claramente abaixo do limiar
                            if db < threshold - 1.5:
                                noise_db = 0.985 * noise_db + 0.015 * db
                                self.noise_db = noise_db
                        elif db < low:
                            above_run = 0
                else:
                    frames.append(frame)
                    total_ms += self.frame_ms
                    threshold = max(noise_db + self.threshold_delta, self.min_threshold_db)
                    low = threshold - 2.0
                    if db >= low:
                        speech_ms += self.frame_ms
                        trail_ms = 0.0
                    else:
                        trail_ms += self.frame_ms
                    if trail_ms >= self.silence_ms or total_ms >= self.max_utt_ms:
                        if speech_ms >= self.min_speech_ms and len(frames) >= 3:
                            out = array("h")
                            for f in frames:
                                out.extend(f)
                            return out
                        # ruído curto: volta a ouvir
                        hearing = False
                        saw_hearing = False
                        frames, speech_ms, trail_ms, total_ms, above_run = [], 0.0, 0.0, 0.0, 0
                        pre.clear()
                        self._set_state("listening")

    # ---------- transcrição + pergunta ao agente ----------
    def _prepare_asr(self, wav_path):
        """Amplifica a fala captada (microfone fraco ganha volume) antes de mandar ao reconhecedor."""
        if not self.asr_gain_db:
            return wav_path
        out = os.path.join(self.asr_dir, os.path.basename(wav_path)[:-4] + ".asr.wav")
        try:
            os.makedirs(self.asr_dir, exist_ok=True)
            af = f"volume={self.asr_gain_db}dB,alimiter=limit=0.95:level=false"
            r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", wav_path, "-af", af,
                                "-ar", str(VOICE_RATE), "-ac", "1", "-c:a", "pcm_s16le", out],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 44:
                return out
        except Exception as e:  # noqa: BLE001
            self.hub.log(f"VOZ normalização ASR falhou: {e!r}")
        return wav_path

    def _whisper(self, wav_path):
        cmd = [self.whisper_bin, "-m", self.model, "-l", "pt", "-nt", "-np", "-f", wav_path]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        if r.returncode != 0:
            raise RuntimeError(f"whisper-cli saiu {r.returncode}: {(r.stderr or '')[-200:]}")
        return " ".join((r.stdout or "").split())

    def transcribe(self, wav_path):
        """Parakeet TDT 0.6B v3 (sherpa-onnx) é quem decide. Whisper-small só entra se o
        runtime/modelo do Parakeet estiver indisponível ou falhar (nunca em cima de silêncio, para não alucinar)."""
        self.last_engine = None
        asr_wav = self._prepare_asr(wav_path)
        try:
            if self.parakeet is not None:
                try:
                    text = self.parakeet.transcribe(asr_wav)
                    self.last_engine = "parakeet"
                    return text
                except Exception as e:  # noqa: BLE001
                    self.hub.log(f"VOZ Parakeet falhou ({e!r}); usando whisper como reserva")
            text = self._whisper(asr_wav)
            if self.clean_text(text):
                self.last_engine = "whisper"
            return text
        finally:
            if asr_wav != wav_path:
                try:
                    os.remove(asr_wav)
                except OSError:
                    pass

    @classmethod
    def clean_text(cls, text):
        t = " ".join((text or "").split()).strip()
        low = t.lower().strip(" .!?…,;:-")
        if low in cls.BLANK:
            return ""
        if (t.startswith("[") and t.endswith("]")) or (t.startswith("(") and t.endswith(")") and len(t.split()) <= 3):
            return ""
        # whisper às vezes devolve só pontuação ou um marcador entre colchetes no fim
        t = re.sub(r"\s*\[(BLANK_AUDIO|Música|Music|Silence|silêncio)\]\s*$", "", t, flags=re.IGNORECASE).strip()
        if not re.search(r"[A-Za-zÀ-ÿ0-9]", t):
            return ""
        return t

    @staticmethod
    def is_noise_text(text):
        """Interjeições/ruídos curtos que não são comando nem pergunta (ex.: 'Uh', 'Hmm', 'Ah')."""
        s = normalize_voice_text(text)
        if not s:
            return True
        if s in {"uh", "um", "ah", "eh", "oh", "hmm", "hum", "ahn", "hein", "hm", "mmm", "amm", "uff", "ops", "e", "a"}:
            return True
        return bool(re.fullmatch(r"(u+h+|a+h+|e+h+|h+m+|u+m+|a+m+|h+a+|a+n+|h+e+i+n+|o+h+|a+h+a+)", s))

    def _handle_utterance(self, samples, gen=None):
        if not self.active or (gen is not None and self._session != gen):
            return
        ms = int(1000.0 * len(samples) / VOICE_RATE)
        path = os.path.join(self.in_dir, f"utt-{int(time.time() * 1000)}.wav")
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(VOICE_RATE)
            w.writeframes(samples.tobytes())
        self._last_audio_ms = ms
        self.hub.log(f"VOZ ouviu {ms} ms de fala → {os.path.basename(path)}")
        self._set_state("transcribing", audio_ms=ms)
        try:
            raw_text = self.transcribe(path)
        except Exception as e:  # noqa: BLE001
            self.last_error = repr(e)
            self.hub.log(f"VOZ erro na transcrição: {e!r}")
            if self.active and (gen is None or self._session == gen):
                self._set_state("listening", error=self.last_error)
            return
        if not self.active or (gen is not None and self._session != gen):
            return  # microfone foi desligado/reiniciado enquanto transcrevia: descarta
        text = self.clean_text(raw_text)
        if not text or self.is_noise_text(text):
            self.hub.log(f"VOZ transcrição vazia/ruído/interjeição ({raw_text!r}) → ignora")
            self._set_state("listening")
            return
        self.last_transcript = text
        engine = self.last_engine or "?"
        self.hub.log(f"VOZ TRANSCREVEU [{engine}]: {text}")
        self._set_state("thinking", transcript=text, audio_ms=ms, engine=engine)
        cmd = match_voice_command(text)
        if cmd:
            self.hub.log(f"VOZ COMANDO {cmd}: {text}")
            handled = False
            try:
                handled = bool(self.hub.run_local_command(cmd, text))
            except Exception as e:  # noqa: BLE001
                self.last_error = repr(e)
                self.hub.log(f"VOZ erro no comando local {cmd}: {e!r}")
            if handled:
                if self.active and (gen is None or self._session == gen) and self.state == "thinking":
                    self._set_state("listening")
                return
        try:
            res = self.hub.voice_ask(text)
        except Exception as e:  # noqa: BLE001
            self.last_error = repr(e)
            self.hub.log(f"VOZ erro ao acionar o agente: {e!r}")
            res = {"ok": False, "error": repr(e)}
            if self.active and (gen is None or self._session == gen) and self.state == "thinking":
                self._set_state("listening")
        self.hub.log("VOZ pergunta ao agente: " + json.dumps(res, ensure_ascii=False)[:300])
        if not (res or {}).get("ok") and self.active and (gen is None or self._session == gen) and self.state == "thinking":
            self._set_state("listening")


PHONE_HTML = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Óculos IA — voz no celular</title>
<style>body{font-family:-apple-system,sans-serif;background:#0d1117;color:#e6edf3;margin:0;padding:26px 20px;text-align:center}
.card{max-width:430px;margin:0 auto}h1{font-size:23px;margin:0 0 8px}p{line-height:1.45;opacity:.85}
button{font-size:20px;padding:16px 28px;border-radius:14px;border:0;background:#2ea043;color:#fff;font-weight:700;margin-top:8px}
button.on{background:#da3633}button:disabled{opacity:.5}.zone{font-size:52px;font-weight:800;margin:22px 0 2px;color:#7ee787}.dist{font-size:22px;opacity:.8;min-height:28px}
.hint{font-size:14px;opacity:.65;margin-top:18px}#voice{font-size:16px;opacity:.95;min-height:24px;margin-top:14px;color:#8b949e}#log{margin-top:16px;font-size:13px;opacity:.75;text-align:left;max-height:220px;overflow:auto}</style></head><body>
<div class="card"><h1>👓 Óculos IA — voz</h1><p>No iPhone: conecte o Bluetooth, abra esta página no Safari, aumente o volume e toque em <b>Ligar voz</b>. O celular precisa estar na mesma rede Wi-Fi do Mac.</p>
<button id="go">Ligar voz</button> <button id="look" style="background:#1f6feb">👁 Olhar agora</button><br>
<button id="mWalk" style="background:#1f6feb;font-size:16px;padding:10px 16px;margin-top:8px">🚶 Andando</button> <button id="mSit" style="background:#484f58;font-size:16px;padding:10px 16px;margin-top:8px">🪑 Parado</button><br>
<button id="mic" disabled style="background:#6e7681;font-size:17px;padding:12px 20px">🎙 Microfone (Mac): desligado</button>
<div id="voice">Voz desligada. Toque em Ligar voz para conversar por voz.</div><div class="zone" id="zone">—</div><div class="dist" id="dist"></div>
<p class="hint">O microfone do Mac fica ouvindo o tempo todo: fale quando quiser. Comandos rápidos: <b>“Olhar agora”</b>, <b>“Qual é a distância?”</b>, <b>“Repetir”</b>, <b>“Que horas são?”</b>, <b>“Silêncio”</b>, <b>“Ajuda”</b>. Qualquer outra pergunta vai para o Builder. O som sai pelo alto-falante ou Bluetooth do iPhone (a página ativa toca; o Mac fica mudo para não dobrar a voz). Mantenha a tela acesa.</p><div id="log"></div></div>
<script>
var cid='p'+Date.now().toString(36)+Math.random().toString(36).slice(2,8);
var es=null, warned=false, player=null, micOn=false, btn=document.getElementById('go'), zoneEl=document.getElementById('zone'), distEl=document.getElementById('dist'), logEl=document.getElementById('log'), micBtn=document.getElementById('mic'), voiceEl=document.getElementById('voice');
var VOICE_TXT={off:'Voz desligada. Toque em Ligar voz para conversar por voz.',starting:'🎙 Abrindo o microfone do Mac…',listening:'🎙 Ouvindo… pode falar.',hearing:'🎙 Ouvindo…',transcribing:'✍️ Transcrevendo…',thinking:'🤖 Pensando na resposta…'};
function ptVoices(){ try{ return speechSynthesis.getVoices().filter(function(v){return v.lang && v.lang.toLowerCase().indexOf('pt')===0;}); }catch(e){ return []; } }
function speak(t){ try{ speechSynthesis.cancel(); var u=new SpeechSynthesisUtterance(t); u.lang='pt-BR'; var vs=ptVoices(); var pref=vs.find(function(v){return /luciana|fernanda|francisca|thalita/i.test(v.name);}) || vs[0]; if(pref) u.voice=pref; u.rate=1.05; u.volume=1.0; speechSynthesis.speak(u); }catch(e){} }
function playAlert(a){ if(!a.text && !a.clip){ return; } if(player && a.clip){ try{ player.pause(); }catch(e){} player.onerror=function(){ if(a.text){ speak(a.text); } }; player.src=a.clip; var pr=player.play(); if(pr && pr.catch){ pr.catch(function(){ if(a.text){ speak(a.text); } }); } return; } if(a.text){ speak(a.text); } }
function addLog(s){ var d=document.createElement('div'); d.textContent=new Date().toLocaleTimeString()+'  '+s; logEl.prepend(d); }
function setMicUI(st,err){ voiceEl.style.color = (st==='error') ? '#ff9f43' : ((st==='off') ? '#8b949e' : '#79c0ff'); if(st==='error'){ voiceEl.textContent='⚠️ Microfone indisponível'+(err?(': '+err):'.'); micOn=false; } else { voiceEl.textContent=VOICE_TXT[st]||st; micOn=(st!=='off'); } micBtn.textContent=micOn?'🎙 Microfone (Mac): ligado':'🎙 Microfone (Mac): desligado'; micBtn.style.background=micOn?'#1f6feb':'#6e7681'; }
function onVoice(a){ if(a.transcript && a.state==='thinking'){ addLog('🎤 Você disse: '+a.transcript); } if(a.state==='error'){ setMicUI('error',a.error); return; } setMicUI(a.state); }
btn.onclick=function(){ if(es){ try{ es.close(); }catch(e){} es=null; btn.textContent='Ligar voz'; btn.className=''; micBtn.disabled=true; if(player){ try{ player.pause(); }catch(e){} } setMicUI('off'); try{ if(navigator.sendBeacon){ navigator.sendBeacon('/voice/listen',JSON.stringify({on:false})); } else { fetch('/voice/listen',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({on:false}),keepalive:true}); } }catch(e){} return; } try{ speechSynthesis.getVoices(); }catch(e){} if(!window.EventSource){ logEl.textContent='Navegador sem EventSource'; return; }
 if(!player){ player=new Audio(); player.setAttribute('playsinline',''); } try{ player.src='/voice/reconectado.wav'; var up=player.play(); if(up && up.catch){ up.catch(function(){}); } }catch(e){}
 es=new EventSource('/events-stream?cid='+encodeURIComponent(cid)); btn.textContent='Voz ligada (toque para pausar)'; btn.className='on'; warned=false; micBtn.disabled=false; voiceEl.textContent='🎙 Abrindo o microfone do Mac…'; voiceEl.style.color='#79c0ff';
 es.onopen=function(){ micBtn.disabled=false; };
 es.onmessage=function(ev){ var a; try{ a=JSON.parse(ev.data); }catch(e){ return; } if(a.type==='mode'){ setModeUI(a.mode); addLog('Modo: '+(a.mode==='parado'?'parado (sem avisos automáticos)':'andando')); return; } if(a.type==='voice_state'){ onVoice(a); return; } if(a.type==='cmd'){ if(a.action==='stop_audio' && (!a.target || a.target===cid)){ if(player){ try{ player.pause(); player.currentTime=0; }catch(e){} } try{ speechSynthesis.cancel(); }catch(e){} } return; } if(!a.zone){ return; } warned=false; zoneEl.textContent=a.zone; distEl.textContent=a.distance_cm ? (Math.round(a.distance_cm)+' cm') : ''; zoneEl.style.color = (a.zone==='PARE') ? '#ff6b6b' : ((a.zone==='AVISO') ? '#f2cc60' : ((a.zone==='FALHA'||a.zone==='SEM_SINAL') ? '#ff9f43' : ((a.zone==='VOZ') ? '#79c0ff' : '#7ee787'))); if(!a.target || a.target===cid){ playAlert(a); if(a.text){ addLog((a.zone==='VOZ'?'🤖 ':'')+a.zone+' — '+a.text); } } };
 es.onerror=function(){ logEl.textContent='Conexão caiu; o navegador tenta reconectar…'; zoneEl.textContent='SEM SINAL'; zoneEl.style.color='#ff9f43'; micBtn.disabled=true; if(!warned){ warned=true; playAlert({clip:'/voice/sem_sinal.wav', text:'Atenção! Sem conexão com o sensor.'}); } };
};
micBtn.onclick=function(){ if(!es) return; var want=!micOn; micBtn.disabled=true; fetch('/voice/listen',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({on:want})}).then(function(r){return r.json();}).then(function(j){ micBtn.disabled=false; if(j && j.state){ setMicUI(j.state,j.error); } }).catch(function(){ micBtn.disabled=false; }); };
function setModeUI(m){ var w=document.getElementById('mWalk'), s=document.getElementById('mSit'); if(!w||!s) return; w.style.background=(m==='andando')?'#1f6feb':'#484f58'; s.style.background=(m==='parado')?'#1f6feb':'#484f58'; }
function postMode(m){ fetch('/mode',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mode:m})}).then(function(r){return r.json();}).then(function(j){ if(j&&j.ok){ setModeUI(j.mode); addLog('Modo: '+(j.mode==='parado'?'parado (sem avisos automáticos)':'andando (avisos ligados)')); } }).catch(function(){}); }
var mw=document.getElementById('mWalk'), mst=document.getElementById('mSit'); if(mw){ mw.onclick=function(){ postMode('andando'); }; } if(mst){ mst.onclick=function(){ postMode('parado'); }; }
fetch('/status').then(function(r){return r.json();}).then(function(j){ if(j&&j.mode){ setModeUI(j.mode); } }).catch(function(){});
var lookBtn=document.getElementById('look'); lookBtn.onclick=function(){ lookBtn.disabled=true; fetch('/look',{method:'POST'}).then(function(r){return r.json();}).then(function(j){ if(!j.ok){ addLog('👁 Olhar: '+(j.error||'falhou')); } else { addLog('👁 Olhar agora: foto pedida ('+j.event_id+')…'); } }).catch(function(e){ addLog('👁 Olhar falhou: '+e); }).finally(function(){ setTimeout(function(){ lookBtn.disabled=false; },1500); }); };
try{ if(navigator.wakeLock){ document.addEventListener('click',function(){ navigator.wakeLock.request('screen').catch(function(){}); },{once:true}); } }catch(e){}
</script></body></html>"""


class Hub:
    def __init__(self, out_dir, trigger=True, zones=None, cooldown_scale=1.0, mac_voice=True, vision_gate=False, agent_voice=False,
                 rotate=180, enhance=True, voice_input=VOICE_INPUT, whisper_model=WHISPER_MODEL, whisper_bin=WHISPER_BIN, sox_bin=SOX_BIN,
                 use_parakeet=True, use_local_tts=True, voice_always=False, use_jev=True, mode=None):
        self.out = out_dir
        os.makedirs(out_dir, exist_ok=True)
        self.vision_gate = vision_gate
        self.agent_voice = agent_voice
        self.rotate = rotate
        self.enhance = enhance
        self.voice_always = voice_always  # escuta contínua desde o boot (independe de página aberta); mic só para pelo botão/--voice-listener off
        _m = (mode or os.environ.get("OCULOS_MODE") or "andando").strip().lower()
        self.mode = _m if _m in ("andando", "parado") else "andando"  # andando: avisos automáticos; parado: só sob demanda (OLHAR/VOZ)
        self._last_mode_skip_log = 0.0
        self._last_aviso_t = 0.0
        self._tel_hist = deque(maxlen=60)  # (t, zone, med) da telemetria recente, para distância suavizada
        self.agent_dir = os.path.join(out_dir, "agent_voice")
        os.makedirs(self.agent_dir, exist_ok=True)
        self.pending_agent = {}  # event_id -> {ev, zone, t} aguardando áudio gerado pelo agente
        self.voice = Voice(self, mac=mac_voice)
        self.voice_clients = 0
        self.voice_listener = VoiceListener(self, input_device=voice_input, model=whisper_model, whisper_bin=whisper_bin, sox_bin=sox_bin, parakeet=use_parakeet)
        self.tts_local = LocalTTS(self) if use_local_tts else None
        self.jev = None
        if use_jev and JevClient is not None and (os.environ.get("OCULOS_JEV") or "1") != "0":
            try:
                self.jev = JevClient.from_env()
            except Exception as e:  # noqa: BLE001
                self.log(f"JEV indisponível: {e!r}")
        if self.jev is not None:
            self.log(f"JEV camada rápida ativa (modelo {self.jev.model}; alertas PARE/AVISO saem pelo Jev, LLM fica para OLHAR/VOZ)")
        self.trigger_enabled = trigger
        self.zones = dict(zones or TRIGGER_ZONES)
        self.cooldown_scale = cooldown_scale
        self.lock = threading.Lock()
        self.serial = None
        self.state = {"started": now_iso(), "last_telemetry": None, "last_event": None, "last_snapshot": None, "triggers": 0, "cam": False, "ready": False,
                      "rotate": rotate, "enhance": bool(enhance), "voice_clients": 0, "voice_always": bool(voice_always),
                      "voice": {"state": "off", "active": False, "input": voice_input, "ts": now_iso()}}
        self.state["jev"] = {"enabled": bool(self.jev), "model": (self.jev.model if self.jev else None)}
        self.state["mode"] = self.mode
        self.last_trigger = {"zone": None, "t": 0.0}
        self.pending = None  # evento esperando a foto
        self._aviso_announced = None  # {"cm","t","event_id"} do último AVISO que chamou o agente (anti-repetição)
        self._livre_since = None      # início do LIVRE contínuo na telemetria (rearma o AVISO depois de AVISO_CLEAR_SECONDS)
        self._fallback_spoken = {}    # event_id -> t: o clipe local de segurança já avisou por esse evento
        self._pending_pare = None     # {"ev","cm","t","frames","last_cm","done","token"} PARE aguardando confirmação de persistência
        self._pare_state = None       # {"cm","t","repeats","cloud_called","cloud_t","cloud_event_id"} obstáculo PARE em andamento
        self._pare_clear_since = None # desde quando a telemetria saiu de PARE (para encerrar o encontro)

    # ---------- utilidades de áudio ----------
    def audio_duration(self, alert):
        """Duração aproximada do que vai tocar (WAV do clipe ou estimativa pelo texto)."""
        clip = (alert or {}).get("clip")
        if clip:
            p = self.voice.resolve_clip_path(clip)
            if p and os.path.exists(p):
                d = wav_seconds(p)
                if d > 0:
                    return d
        text = (alert or {}).get("text") or ""
        return max(1.5, min(25.0, 0.35 * len(text.split()) + 1.2))

    def on_voice_client(self, delta):
        """Conta as páginas /events-stream abertas. Ao entrar uma página, garante o microfone do Mac ligado.
        Com --voice-always (padrão) o microfone continua ouvindo mesmo sem página; só desliga por pedido explícito."""
        with self.lock:
            self.voice_clients = max(0, self.voice_clients + delta)
            n = self.voice_clients
            self.state["voice_clients"] = n
        if delta > 0:
            # idempotente: cobre o caso de uma conexão antiga ainda contada como aberta (ping de 12 s)
            self.voice_listener.start()
        elif n == 0 and delta < 0 and not self.voice_always:
            self.voice_listener.stop()

    # ---------- comandos locais falados (rápidos, sem nuvem/cota) ----------
    def local_say(self, text, intent=None, clip_url=None):
        """Responde um comando local na voz do Builder: TTS offline (~1,3 s) e entrega pelo mesmo caminho do /say."""
        eid = f"cmd-{int(time.time() * 1000)}"
        ts = now_iso()
        if clip_url:
            p = self.voice.resolve_clip_path(clip_url)
            if not (p and os.path.exists(p)):
                clip_url = None
        if not clip_url and text and self.tts_local is not None:
            out = os.path.join(self.agent_dir, f"agent-{eid}.wav")
            try:
                self.tts_local.synthesize(text, out)
                clip_url = "/voice-agent/" + os.path.basename(out)
            except Exception as e:  # noqa: BLE001
                self.log(f"TTS local falhou ({e!r}); usando a voz do sistema como reserva")
                try:
                    if os.path.exists(out):
                        os.remove(out)
                except OSError:
                    pass
        alert = {"type": "alert", "ts": ts, "epoch": time.time(), "zone": "VOZ", "distance_cm": None, "text": text,
                 "clip": clip_url, "agent": False, "local": True, "intent": intent, "event_id": eid}
        with self.lock:
            self.state["last_agent_audio"] = {"event_id": eid, "zone": "VOZ", "text": text, "clip": clip_url, "ts": ts,
                                              "local": True, "intent": intent}
        self.log("COMANDO FALOU " + json.dumps({"intent": intent, "text": text, "clip": clip_url, "tts_ms": getattr(self.tts_local, "last_ms", None)}, ensure_ascii=False))
        self.voice._emit(alert)
        return alert

    def stop_current_audio(self):
        """Silencia agora: para o afplay/say do Mac, cancela adiados e manda a página ativa pausar o áudio."""
        self.voice.cancel_current()
        proc = self.voice.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        self.voice.broadcast({"type": "cmd", "action": "stop_audio", "ts": now_iso()})
        listener = self.voice_listener
        listener.suppress_until = time.time()
        if listener.active:
            listener._set_state("listening")

    def set_mode(self, mode):
        """Troca o modo de uso: 'andando' (avisos automáticos PARE/AVISO/FALHA) ou 'parado' (trabalho sentado:
        o sonar não fala sozinho; OLHAR/VOZ continuam). Reseta estados do sonar para o próximo modo começar limpo."""
        mode = (mode or "").strip().lower()
        if mode not in ("andando", "parado"):
            return {"ok": False, "error": "modo inválido (use 'andando' ou 'parado')"}
        old = self.mode
        self.mode = mode
        with self.lock:
            self.state["mode"] = mode
            self._pending_pare = None
            self._pare_state = None
            self._pare_clear_since = None
            self._aviso_announced = None
            self._livre_since = None
            self._last_aviso_t = 0.0
            self.last_trigger = {"zone": None, "t": 0.0}
        if old != mode:
            self.log("MODO alterado: %s → %s%s" % (old, mode, " (avisos automáticos do sonar DESLIGADOS; OLHAR/VOZ continuam)" if mode == "parado" else " (avisos PARE/AVISO/FALHA ligados)"))
        self.voice.broadcast({"type": "mode", "mode": mode, "ts": now_iso()})
        return {"ok": True, "mode": mode, "old": old}

    def _smoothed_cm(self, zone, fallback=None, window=None):
        """Mediana da telemetria válida recente da mesma zona (para falar distância estável, sem picos de eco)."""
        window = DIST_SMOOTH_WINDOW if window is None else window
        now = time.time()
        with self.lock:
            hist = list(self._tel_hist)
        vals = []
        for t, z, med in hist:
            if z == zone and (now - t) <= window:
                cm = self._sanitize_cm(med)
                if cm is not None:
                    vals.append(cm)
        fb = self._sanitize_cm(fallback)
        if fb is not None:
            vals.append(fb)  # a leitura do EVENT entra na mediana (não domina sozinha um pico isolado)
        if vals:
            vals.sort()
            n = len(vals)
            return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0
        return None

    @staticmethod
    def _sanitize_cm(value, lo=3.0, hi=400.0):
        """Distância confiável do HC-SR04: número entre lo e hi cm (descarta ruído 0,0–0,2 cm, '-', NaN)."""
        try:
            cm = float(value)
        except (TypeError, ValueError):
            return None
        if cm != cm or cm < lo or cm > hi:
            return None
        return cm

    def _current_distance_cm(self, allowed_zones=("PARE", "AVISO")):
        """Distância válida da telemetria ATUAL, só quando o sonar está em PARE/AVISO e a leitura é confiável (3–400 cm)."""
        with self.lock:
            lt = dict(self.state.get("last_telemetry") or {})
        if allowed_zones and lt.get("zone") not in allowed_zones:
            return None
        return self._sanitize_cm(lt.get("med"))

    def run_local_command(self, intent, text=None):
        """Executa um comando falado localmente. Devolve True se tratou (não vai para a nuvem)."""
        if intent == "silenciar":
            self.stop_current_audio()
            self.log("VOZ COMANDO silenciar: áudio interrompido")
            return True
        if intent == "ping":
            self.local_say("Tô ouvindo, sim. Pode falar.", intent=intent)
            return True
        if intent == "modo_parado":
            self.set_mode("parado")
            self.local_say("Modo parado. Não aviso obstáculos sozinho; peça olhar agora para eu descrever o ambiente.", intent=intent)
            return True
        if intent == "modo_andando":
            self.set_mode("andando")
            self.local_say("Modo andando. Avisos de obstáculo ligados.", intent=intent)
            return True
        if intent == "ajuda":
            self.local_say("Você pode dizer: olhar agora; qual é a distância; repetir; que horas são; silêncio; ou fazer uma pergunta. Estou ouvindo.", intent=intent)
            return True
        if intent == "repetir":
            last = self.state.get("last_agent_audio") or {}
            if last.get("text"):
                self.local_say(last["text"], intent=intent, clip_url=last.get("clip"))
            else:
                self.local_say("Ainda não tenho uma resposta para repetir.", intent=intent)
            return True
        if intent == "hora":
            now = dt.datetime.now()
            h, m = now.hour, now.minute
            if h == 0:
                base = "É meia-noite" if m == 0 else "É meia-noite e"
            elif h == 1:
                base = "É uma hora" if m == 0 else "É uma hora e"
            else:
                base = f"São {h} horas" if m == 0 else f"São {h} horas e"
            phrase = (base + " em ponto.") if m == 0 else f"{base} {m} minutos."
            self.local_say(phrase, intent=intent)
            return True
        if intent == "distancia":
            with self.lock:
                lt = dict(self.state.get("last_telemetry") or {})
            zone = lt.get("zone")
            cm = self._sanitize_cm(lt.get("med"))
            if zone == "FALHA":
                phrase = "O sensor está sem leitura agora."
            elif zone == "PARE":
                phrase = (f"Cuidado! Tem um obstáculo a {dist_ptbr(cm)}." if cm is not None
                          else "Cuidado! Tem um obstáculo muito perto, mas sem leitura exata de distância.")
            elif zone == "AVISO":
                phrase = (f"Tem um obstáculo à frente, a {dist_ptbr(cm)}." if cm is not None
                          else "Tem um obstáculo à frente, mas sem leitura exata de distância agora.")
            elif cm is not None:
                phrase = f"O objeto mais próximo está a {dist_ptbr(cm)}. O caminho está livre."
            else:
                phrase = "Nada ao alcance do sensor. O caminho está livre."
            self.local_say(phrase, intent=intent)
            return True
        if intent == "olhar":
            res = self.look_now()
            if res.get("ok"):
                self.local_say("Olhando agora.", intent=intent)
            else:
                err = res.get("error") or ""
                if "andamento" in err:
                    phrase = "Espere um instante. Ainda estou olhando."
                elif "placa" in err or "câmera" in err:
                    phrase = "Não consegui olhar: a câmera não está conectada."
                else:
                    phrase = "Não consegui olhar agora."
                self.local_say(phrase, intent=intent)
            return True
        return False

    # ---------- log ----------
    def log(self, msg):
        line = f"[{dt.datetime.now().strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        try:
            with open(os.path.join(self.out, "relay.log"), "a") as f:
                f.write(line + "\n")
        except OSError:
            pass

    # ---------- trigger ----------
    def fire(self, ev, snapshot=None):
        payload = dict(ev)
        payload["snapshot"] = snapshot
        payload["hub_ts"] = now_iso()
        if self.trigger_enabled:
            try:
                if not (BRIDGE_URL and AGENT_ID and ROUTINE_ID):
                    raise RuntimeError("ponte não configurada: defina OCULOS_BRIDGE_URL, OCULOS_BRIDGE_AGENT_ID e OCULOS_BRIDGE_ROUTINE_ID (ou use --no-trigger)")
                headers = {"Content-Type": "application/json"}
                if BRIDGE_TOKEN:
                    headers["Authorization"] = "Bearer " + BRIDGE_TOKEN
                body = json.dumps({"payload": json.dumps(payload, ensure_ascii=False)}).encode()
                req = urllib.request.Request(f"{BRIDGE_URL}/v1/agents/{AGENT_ID}/routines/{ROUTINE_ID}/run", data=body, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=10) as r:
                    resp = r.read().decode("utf-8", "replace")
                with self.lock:
                    self.state["triggers"] += 1
                self.log(f"TRIGGER OK HTTP {r.status} {resp[:160]}")
                return {"ok": True, "status": r.status, "body": resp[:400]}
            except urllib.error.HTTPError as e:
                try:
                    msg = e.read().decode("utf-8", "replace")[:300]
                except Exception:  # noqa: BLE001
                    msg = ""
                self.log(f"TRIGGER ERRO HTTP {e.code}: {msg}")
                return {"ok": False, "status": e.code, "error": msg or repr(e)}
            except Exception as e:  # noqa: BLE001
                self.log(f"TRIGGER ERRO: {e!r}")
                return {"ok": False, "error": repr(e)}
        self.log("TRIGGER (dry-run) " + json.dumps(payload, ensure_ascii=False)[:300])
        return {"ok": True, "dry_run": True}

    # ---------- AVISO sem repetição (modo agente) ----------
    def _aviso_skip_reason(self, d, now):
        """Devolve o motivo para NÃO chamar o agente por esse AVISO, ou None se ele é novidade."""
        cm = float(d) if isinstance(d, (int, float)) else None
        with self.lock:
            ann = self._aviso_announced
            pending_chat = any(v.get("zone") in ("VOZ", "OLHAR") for v in self.pending_agent.values())
        if pending_chat:
            return "há pergunta/resposta em andamento (o AVISO não interrompe; o fallback local cobre a segurança)"
        if ann is not None:
            prev = ann.get("cm")
            if prev is None and cm is None:
                same = True
            elif prev is not None and cm is not None:
                same = abs(cm - prev) < AVISO_CHANGE_CM
            else:
                same = False
            if same:
                if prev is None and cm is None:
                    return "mesmo obstáculo já anunciado (agora sem leitura, há %.0fs)" % (now - ann.get("t", now))
                return "mesmo obstáculo já anunciado a %.0f cm (agora %.0f cm, há %.0fs)" % (prev, cm, now - ann.get("t", now))
        return None

    def _track_zone_telemetry(self, kv):
        """Telemetria contínua (TEL), a ~17 Hz:
        - confirma um PARE pendente quando a leitura persiste (3 quadros < 60 cm);
        - encerra o 'encontro' de PARE depois de PARE_CLEAR_SECONDS fora de PARE;
        - depois de AVISO_CLEAR_SECONDS de LIVRE de verdade, rearma o AVISO para o próximo obstáculo."""
        zone = kv.get("zone")
        now = time.time()
        try:
            med = float(kv.get("med")) if kv.get("med") not in (None, "-") else None
        except (TypeError, ValueError):
            med = None
        if zone == "PARE" and med is not None and med < PARE_MIN_CM:
            return  # eco curto espúrio (crosstalk), não é obstáculo: não quebra um LIVRE contínuo
        confirmed = None
        with self.lock:
            if zone in ("PARE", "AVISO") and med is not None:
                self._tel_hist.append((now, zone, med))
            pp = self._pending_pare
            if pp is not None and not pp["done"] and zone == "PARE" and (med is None or med < 60.0):
                pp["frames"] += 1
                if med is not None:
                    pp["last_cm"] = med
                    pp.setdefault("cms", []).append(med)
                if self._pare_should_confirm(pp):
                    pp["done"] = True
                    self._pending_pare = None
                    confirmed = pp
            if zone == "PARE":
                self._pare_clear_since = None
            elif self._pare_state is not None:
                if self._pare_clear_since is None:
                    self._pare_clear_since = now
                elif (now - self._pare_clear_since) >= PARE_CLEAR_SECONDS:
                    self.log("PARE encerrado: %.1f s fora de PARE (próximo PARE será tratado como novo obstáculo)" % (now - self._pare_clear_since))
                    self._pare_state = None
                    self._pare_clear_since = None
            if zone == "LIVRE":
                if self._livre_since is None:
                    self._livre_since = now
                elif self._aviso_announced is not None and (now - self._livre_since) >= AVISO_CLEAR_SECONDS:
                    self.log("AVISO rearmado: caminho LIVRE por %.1f s" % (now - self._livre_since))
                    self._aviso_announced = None
            else:
                self._livre_since = None
        if confirmed is not None:
            self._confirm_pare(confirmed)

    # ---------- eventos ----------
    def handle_event(self, ev, allow_snapshot_request=True):
        ev = dict(ev)
        ev.setdefault("device", "oculos-ia-bench")
        ev.setdefault("ts", int(time.time()))
        ev["hub_ts"] = now_iso()
        with self.lock:
            self.state["last_event"] = ev
            with open(os.path.join(self.out, "events.jsonl"), "a") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        self.log("EVENT " + json.dumps(ev, ensure_ascii=False))
        zone = ev.get("zone")
        d = ev.get("distance_cm")
        if zone in ("PARE", "AVISO") and isinstance(d, (int, float)) and d < 3.0:
            now = time.time()
            if now - getattr(self, "_last_noise_ev_log", 0.0) > 5.0:
                self._last_noise_ev_log = now
                self.log(f"EVENT {zone} ignorado: {d:.1f} cm < 3 cm (eco curto espúrio; sem foto/trigger)")
            return
        if ev.get("test") or zone not in self.zones:
            if ev.get("test"):
                res = self.fire(ev, None)
                self.log("SELFTEST " + json.dumps(res))
            return
        now = time.time()
        if self.mode == "parado" and zone in ("PARE", "AVISO", "FALHA"):
            # Modo parado/trabalho: o sonar não interrompe sozinho (mesa, monitor, cadeira são obstáculos esperados).
            # OLHAR/VOZ continuam; para voltar aos avisos automáticos, mude para o modo andando.
            if now - self._last_mode_skip_log > 15.0:
                self._last_mode_skip_log = now
                self.log(f"modo parado: EVENT {zone} ignorado (sem aviso automático; peça 'olhar agora' ou mude para modo andando)")
            return
        if zone == "PARE" and self.agent_voice:
            self._arm_pare_confirm(ev, d, now)
            return
        if zone == "FALHA" and self.agent_voice:
            self._handle_falha_local(ev, now)
            return
        self._process_event(ev, now, allow_snapshot_request)

    def _process_event(self, ev, now=None, allow_snapshot_request=True):
        """Fluxo genérico (AVISO no modo agente; PARE/FALHA/AVISO no modo local com clipes): cooldown,
        supressão de AVISO repetido, trigger ao agente e pedido de foto."""
        zone = ev.get("zone")
        d = ev.get("distance_cm")
        now = time.time() if now is None else now
        if zone == "AVISO":
            d_s = self._smoothed_cm("AVISO", d)
            if d_s is not None:
                d = d_s
                ev["distance_cm"] = d_s
        with self.lock:
            lt = dict(self.last_trigger)
        same = lt["zone"] == zone
        if same and (now - lt["t"]) < self.zones[zone] * self.cooldown_scale:
            self.log(f"cooldown {zone}: não dispara de novo agora")
            return
        if zone == "AVISO" and self.agent_voice:
            # AVISO não corta conversa nem repete o mesmo obstáculo: só chama o agente se for novidade.
            skip = self._aviso_skip_reason(d, now)
            if skip:
                with self.lock:
                    self.last_trigger = {"zone": zone, "t": now}  # reavalia só depois do cooldown (evita spam de log/eventos)
                self.log(f"AVISO não chama o agente: {skip}")
                return
            with self.lock:
                since = now - self._last_aviso_t
            if since < AVISO_MIN_GAP:
                with self.lock:
                    self.last_trigger = {"zone": zone, "t": now}
                self.log("AVISO recente há %.1f s: não repete agora (evita tagarelice com eco oscilando)" % since)
                return
        with self.lock:
            self.last_trigger = {"zone": zone, "t": now}
            if zone == "AVISO":
                self._last_aviso_t = now
        ev["event_id"] = f"{int(time.time() * 1000)}-{zone}"
        if zone == "AVISO" and self.agent_voice:
            with self.lock:
                self._aviso_announced = {"cm": (float(d) if isinstance(d, (int, float)) else None), "t": now, "event_id": ev["event_id"]}
        jev_fast = bool(self.jev is not None and self.agent_voice and zone == "AVISO")
        if self.agent_voice and not jev_fast:
            with self.lock:
                self.pending_agent[ev["event_id"]] = {"ev": ev, "zone": zone, "t": now}
            delay = AGENT_FALLBACK_DELAY.get(zone, 9.0) * max(self.cooldown_scale, 0.01)
            t = threading.Timer(delay, self._agent_fallback, args=(ev["event_id"],))
            t.daemon = True
            t.start()
        self.pending = ev
        if allow_snapshot_request and self.serial is not None:
            self.send_serial(b"c")  # resposta IMG_BEGIN..IMG_END é tratada no reader
        else:
            snap = os.path.join(self.out, "latest.jpg")
            self.pending = None
            if jev_fast:
                if os.path.exists(snap):
                    self._spawn_jev(ev, snap)
                else:
                    self._jev_fallback_generic(ev, "sem foto para o Jev")
            else:
                self.fire(ev, snap if os.path.exists(snap) else None)

    # ---------- PARE/FALHA locais e imediatos (modo agente) ----------
    @staticmethod
    def _pare_should_confirm(pp):
        """Confirma PARE com 3 quadros TEL (~180 ms) OU com 1 quadro já a ≥20 cm (obstáculo real; eco instável
        não pode fazer o PARE sumir). Picos de mesa/fios (3–12 cm, 1–2 quadros) continuam sendo ignorados."""
        if pp["frames"] >= PARE_CONFIRM_FRAMES:
            return True
        cms = list(pp.get("cms") or [])
        if pp.get("cm") is not None and pp["cm"] >= PARE_MIN_CM:
            cms.append(pp["cm"])
        return bool(cms) and max(cms) >= PARE_FAR_CONFIRM_CM

    def _arm_pare_confirm(self, ev, d, now):
        """PARE ≥ PARE_MIN_CM não fala nem chama o agente na hora: espera persistência (~60–180 ms) na telemetria."""
        cm = float(d) if isinstance(d, (int, float)) else None
        with self.lock:
            pp = self._pending_pare
            if pp is not None and not pp["done"]:
                if cm is not None and pp.get("cm") is not None and abs(cm - pp["cm"]) < 20.0:
                    pp["frames"] += 1  # segundo EVENT PARE na mesma janela reforça a confirmação
                return
            token = object()
            pp = {"ev": dict(ev), "cm": cm, "t": now, "frames": 0, "last_cm": cm, "cms": [cm] if cm is not None else [], "done": False, "token": token}
            self._pending_pare = pp
        t = threading.Timer(PARE_CONFIRM_WINDOW, self._pare_confirm_timeout, args=(token,))
        t.daemon = True
        t.start()
        self.log("PARE recebido (%s cm): confirmando persistência por até %.0f ms…" % (
            "?" if cm is None else "%.1f" % cm, PARE_CONFIRM_WINDOW * 1000))

    def _pare_confirm_timeout(self, token):
        confirmed = None
        dropped = None
        with self.lock:
            pp = self._pending_pare
            if pp is not None and pp.get("token") is token:
                if pp["done"]:
                    return  # já confirmado pela telemetria
                self._pending_pare = None
                if self._pare_should_confirm(pp):
                    pp["done"] = True
                    confirmed = pp
                else:
                    dropped = pp
        if confirmed is not None:
            self._confirm_pare(confirmed)
        elif dropped is not None:
            self.log("PARE transitório ignorado: %.1f cm com %d leitura(s) em %.0f ms (eco curto/ruído; sem fala, sem agente)" % (
                dropped.get("cm") if dropped.get("cm") is not None else -1.0, dropped["frames"], PARE_CONFIRM_WINDOW * 1000))

    def _confirm_pare(self, pp):
        ev = dict(pp["ev"])
        # distância robusta: mediana das leituras PARE da janela (empate para o lado mais perto = conservador)
        cms = sorted(c for c in (pp.get("cms") or []) if c is not None and c >= PARE_MIN_CM)
        cm = cms[(len(cms) - 1) // 2] if cms else None
        cm = self._sanitize_cm(cm)
        if cm is not None:
            ev["distance_cm"] = cm
        self.log("PARE confirmado (%.1f cm, %d leitura(s))" % (cm if cm is not None else -1.0, pp["frames"]))
        self._on_confirmed_pare(ev)

    def _handle_falha_local(self, ev, now):
        """FALHA (sensor sem leitura) fala pelo clipe local na hora e NÃO chama o agente (não há foto a descrever)."""
        with self.lock:
            lt = dict(self.last_trigger)
        if lt["zone"] == "FALHA" and (now - lt["t"]) < self.zones["FALHA"] * self.cooldown_scale:
            self.log("cooldown FALHA: não repete agora")
            return
        with self.lock:
            self.last_trigger = {"zone": "FALHA", "t": now}
        ev["event_id"] = f"{int(time.time() * 1000)}-FALHA"
        alert = self.voice.make_alert("FALHA", None)
        alert.update({"agent": False, "local": True, "safety": True, "event_id": ev["event_id"]})
        self.log("FALHA: clipe local imediato (agente não é chamado)")
        self.voice._emit(alert)

    def _on_confirmed_pare(self, ev):
        """PARE confirmado: clipe local IMEDIATO (prioridade 3). O agente é chamado UMA vez por obstáculo só para
        complementar com o contexto visual; repetição estática não fala nem gasta cota."""
        cm = self._sanitize_cm(ev.get("distance_cm"))
        now = time.time()
        speak = False
        reason = ""
        aviso_rearm = None
        with self.lock:
            st = self._pare_state
            closer = bool(st is not None and cm is not None and st.get("cm") is not None and (st["cm"] - cm) >= PARE_CLOSER_CM)
            if st is None:
                st = {"cm": cm, "t": now, "repeats": 0, "cloud_called": False, "cloud_t": 0.0, "cloud_event_id": None}
                self._pare_state = st
                speak = True
                reason = "novo obstáculo"
            elif closer:
                prev_cm = st.get("cm")
                st.update({"cm": cm, "t": now, "repeats": 0})
                speak = True
                reason = "ficou %.0f cm mais perto" % (prev_cm - cm)
            elif (now - st["t"]) >= PARE_REPEAT_SECONDS and st["repeats"] < PARE_MAX_REPEATS:
                st["t"] = now
                st["repeats"] += 1
                if cm is not None:
                    st["cm"] = cm
                speak = True
                reason = "lembrete %d/%d" % (st["repeats"], PARE_MAX_REPEATS)
            else:
                reason = "mesmo obstáculo a %.0f cm (aviso já dado há %.1f s; sem repetir nem chamar o agente)" % (
                    st.get("cm") if st.get("cm") is not None else -1.0, now - st["t"])
            cloud_ok = not st["cloud_called"]
            if cloud_ok:
                st["cloud_called"] = True
                st["cloud_t"] = now
            if self._aviso_announced is not None:
                aviso_rearm = self._aviso_announced.get("cm")
                self._aviso_announced = None
            self.last_trigger = {"zone": "PARE", "t": now}
            for k in [k for k, v in self.pending_agent.items() if v.get("zone") == "PARE" and now - v.get("t", 0.0) > 90.0]:
                self.pending_agent.pop(k, None)
            if aviso_rearm is not None:
                self.log("AVISO rearmado: houve PARE real (%s cm)" % (("%.0f" % cm) if cm is not None else "?"))
        if speak:
            alert = self.voice.make_alert("PARE", cm)
            alert.update({"agent": False, "local": True, "safety": True, "event_id": ev.get("event_id") or ("pare-%d" % int(now * 1000))})
            self.log("PARE confirmado: clipe local imediato (%s) — %s" % (("%.1f cm" % cm) if cm is not None else "sem distância", reason))
            self.voice._emit(alert)  # prioridade 3: interrompe qualquer áudio na hora
        else:
            self.log("PARE ignorado: %s" % reason)
        if not cloud_ok:
            return
        ev = dict(ev)
        ev["event_id"] = f"{int(time.time() * 1000)}-PARE"
        with self.lock:
            if self._pare_state is not None:
                self._pare_state["cloud_event_id"] = ev["event_id"]
            if self.jev is None:
                self.pending_agent[ev["event_id"]] = {"ev": ev, "zone": "PARE", "t": now}
        self.pending = ev
        if self.serial is not None:
            self.send_serial(b"c")
        else:
            snap = os.path.join(self.out, "latest.jpg")
            self.pending = None
            if self.jev is not None:
                if os.path.exists(snap):
                    self._spawn_jev(ev, snap)
            else:
                res = self.fire(ev, snap if os.path.exists(snap) else None)
                if not (res or {}).get("ok"):
                    self.log("PARE: agente não pôde ser acionado para o contexto visual (o clipe local já falou; sem fallback)")

    # ---------- camada rápida Jev (classificação de cena via Vercel AI Gateway) ----------
    def _spawn_jev(self, ev, path):
        t = threading.Thread(target=self._jev_decide, args=(ev, path), name="jev-decide", daemon=True)
        t.start()

    def _jev_fallback_generic(self, ev, why="incerteza do Jev", cm=None):
        """Sem classificação confiável do Jev: AVISO fala o clipe genérico; PARE já falou o clipe local."""
        if ev.get("zone") != "AVISO":
            return
        alert = self.voice.make_alert("AVISO", cm if cm is not None else self._sanitize_cm(ev.get("distance_cm")))
        alert.update({"agent": False, "fallback": True, "jev": False, "event_id": ev.get("event_id"), "note": why})
        self.log("JEV incerto → clipe genérico de AVISO (%s)" % why)
        self.voice._emit(alert)

    def _jev_decide(self, ev, path):
        zone = ev.get("zone") or "AVISO"
        eid = ev.get("event_id") or f"jev-{int(time.time() * 1000)}"
        cm = self._sanitize_cm(ev.get("distance_cm"))
        if cm is None:  # EVENT sem distância numérica: tenta a telemetria atual, se estiver na mesma zona
            with self.lock:
                lt = dict(self.state.get("last_telemetry") or {})
            if lt.get("zone") == zone:
                cm = self._sanitize_cm(lt.get("med"))
        jev = self.jev
        if jev is None:
            self._jev_fallback_generic(ev, "Jev não configurado", cm)
            return
        t0 = time.time()
        try:
            res = classify_glasses(jev, jev_state_text(zone, cm), path)
        except Exception as e:  # noqa: BLE001
            self.log(f"JEV erro na classificação ({e}) → fallback local")
            self._jev_fallback_generic(ev, "erro no Jev", cm)
            return
        phrase, why = jev_phrase_for_zone(zone, res, cm)
        self.log("JEV classificou " + json.dumps({"zone": zone, "tem_obstaculo": round(res.get("tem_obstaculo", 0.0), 2), "tipo": res.get("tipo"), "tipo_conf": round(res.get("tipo_conf", 0.0), 2), "risco": res.get("risco"), "ms": res.get("ms"), "cost": res.get("cost"), "frase": phrase, "motivo": why}, ensure_ascii=False))
        if not phrase:
            self._jev_fallback_generic(ev, why, cm)
            return
        clip = None
        if self.tts_local is not None and self.tts_local.available():
            try:
                safe_id = "".join(ch for ch in eid if ch.isalnum() or ch in "-_") or str(int(time.time()))
                out = os.path.join(self.agent_dir, f"agent-jev-{safe_id}.wav")
                self.tts_local.synthesize(phrase, out)
                clip = "/voice-agent/" + os.path.basename(out)
            except Exception as e:  # noqa: BLE001
                self.log(f"JEV TTS local falhou ({e!r}); fala o texto pelo sistema")
        # PARE vira complemento "VOZ" (prioridade 2): entra na fila e toca logo depois do clipe local de PARE (prioridade 3)
        azone = "VOZ" if zone == "PARE" else zone
        alert = {"type": "alert", "ts": now_iso(), "epoch": time.time(), "zone": azone, "distance_cm": cm,
                 "text": phrase, "clip": clip, "agent": False, "local": True, "jev": True, "event_id": eid,
                 "intent": "jev", "latency_ms": res.get("ms")}
        with self.lock:
            self.state["last_agent_audio"] = {"event_id": eid, "zone": zone, "text": phrase, "clip": clip, "ts": alert["ts"], "jev": True}
        self.log("JEV FALOU " + json.dumps({"event_id": eid, "zone": zone, "tipo": res.get("tipo"), "text": phrase, "clip": clip, "total_ms": int((time.time() - t0) * 1000), "cost": res.get("cost")}, ensure_ascii=False))
        self.voice.emit(alert)

    # ---------- voz decidida pelo agente (/say) ----------
    def _agent_fallback(self, event_id):
        with self.lock:
            p = self.pending_agent.pop(event_id, None)
        if p is None:
            return  # o agente respondeu a tempo
        ev = p["ev"]
        zone = p["zone"]
        with self.lock:
            self._fallback_spoken[event_id] = time.time()
            if len(self._fallback_spoken) > 64:
                cutoff = time.time() - 180.0
                self._fallback_spoken = {k: v for k, v in self._fallback_spoken.items() if v >= cutoff}
        if zone == "OLHAR":
            alert = {"type": "alert", "ts": now_iso(), "epoch": time.time(), "zone": "OLHAR", "distance_cm": ev.get("distance_cm"),
                     "text": CLIP_TEXTS["limitado.wav"], "clip": "/voice/limitado.wav", "agent": False, "fallback": True,
                     "event_id": event_id, "note": "agente não pôde analisar a foto agora (cota/limite ou demora)"}
            self.log("FALLBACK OLHAR: aviso de limite para " + event_id)
            self.voice._emit(alert)
            return
        if zone == "VOZ":
            alert = {"type": "alert", "ts": now_iso(), "epoch": time.time(), "zone": "VOZ", "distance_cm": ev.get("distance_cm"),
                     "text": CLIP_TEXTS["voz_falhou.wav"], "clip": "/voice/voz_falhou.wav", "agent": False, "fallback": True,
                     "event_id": event_id, "user_text": ev.get("user_text"),
                     "note": "agente não pôde responder a fala agora (cota/limite ou demora)"}
            self.log("FALLBACK VOZ: aviso de indisponibilidade para " + event_id)
            self.voice._emit(alert)
            return
        alert = self.voice.make_alert(zone, ev.get("distance_cm"))
        alert.update({"agent": False, "fallback": True, "event_id": event_id,
                      "note": "agente não respondeu em %.1fs; clipe local de segurança" % AGENT_FALLBACK_DELAY.get(zone, 9.0)})
        self.log("FALLBACK local: agente demorou para " + event_id)
        self.voice._emit(alert)

    def agent_say(self, payload):
        """Recebe a decisão falada do agente: {"event_id","text","audio_path","zone"?}."""
        event_id = str(payload.get("event_id") or "")
        text = (payload.get("text") or "").strip()
        audio_path = payload.get("audio_path") or ""
        with self.lock:
            p = self.pending_agent.pop(event_id, None)
            last_ev = self.state.get("last_event") or {}
        ev = (p or {}).get("ev") or last_ev
        zone = payload.get("zone") or ev.get("zone") or "AVISO"
        final = None
        clip_url = None
        try:
            if audio_path and os.path.isfile(audio_path) and audio_path.lower().endswith(".wav"):
                data = open(audio_path, "rb").read()
                if data[:4] == b"RIFF":
                    safe_id = "".join(ch for ch in event_id if ch.isalnum() or ch in "-_") or str(int(time.time()))
                    final = os.path.join(self.agent_dir, f"agent-{safe_id}.wav")
                    tmp = final + ".tmp"
                    with open(tmp, "wb") as f:
                        f.write(data)
                    os.replace(tmp, final)
                    clip_url = "/voice-agent/" + os.path.basename(final)
                else:
                    self.log(f"AGENTE audio inválido (não é WAV): {audio_path}")
        except Exception as e:  # noqa: BLE001
            self.log(f"AGENTE erro lendo áudio: {e!r}")
        if not text and zone in ZONE_CLIP:
            text = CLIP_TEXTS.get(ZONE_CLIP[zone], "")
        alert = {"type": "alert", "ts": now_iso(), "epoch": time.time(), "zone": zone,
                 "distance_cm": ev.get("distance_cm"), "text": text, "clip": clip_url,
                 "agent": True, "event_id": event_id}
        if zone == "PARE":
            with self.lock:
                st = self._pare_state
                st_cloud_t = st.get("cloud_t", 0.0) if st else 0.0
                st_ev = st.get("cloud_event_id") if st else None
            if st is None or st_ev != event_id or (time.time() - st_cloud_t) > PARE_AGENT_MAX_AGE:
                self.log(f"AGENTE PARE tardio ignorado: obstáculo já saiu do PARE ou resposta não é do encontro atual ({event_id})")
                return alert
            # o clipe local já disse "Pare!" na hora; o agente só complementa — não repetir a interjeição
            cleaned = re.sub(r"^\s*pare\b[\s!.,;:—–-]*", "", text, flags=re.IGNORECASE).strip()
            if cleaned and cleaned != text:
                cleaned = cleaned[0].upper() + cleaned[1:]
                alert["text"] = cleaned
                text = cleaned
                # o áudio do agente também começa com "Pare!" → gera o complemento limpo na voz local (TTS offline)
                new_clip = None
                if self.tts_local is not None:
                    try:
                        safe_id = "".join(ch for ch in event_id if ch.isalnum() or ch in "-_") or str(int(time.time()))
                        out = os.path.join(self.agent_dir, f"agent-{safe_id}-ctx.wav")
                        self.tts_local.synthesize(cleaned, out)
                        new_clip = "/voice-agent/" + os.path.basename(out)
                    except Exception as e:  # noqa: BLE001
                        self.log(f"AGENTE PARE: TTS local falhou ({e!r}); fala o texto pelo sistema")
                alert["clip"] = new_clip
                clip_url = new_clip
        if zone == "AVISO":
            with self.lock:
                already = event_id in self._fallback_spoken
                pending_chat = any(v.get("zone") in ("VOZ", "OLHAR") for v in self.pending_agent.values())
            if already:
                # o clipe local de segurança já deu o aviso desse evento; repetir a mesma coisa em seguida cortava o clipe
                self.log(f"AGENTE AVISO tardio ignorado: o clipe local já avisou por {event_id}")
                return alert
            if pending_chat:
                # resposta à pergunta do usuário está a caminho: o AVISO (cortesia) não entra na frente
                self.log(f"AGENTE AVISO ignorado: há pergunta/resposta em andamento ({event_id})")
                return alert
        with self.lock:
            self.state["last_agent_audio"] = {"event_id": event_id, "zone": zone, "text": text, "clip": clip_url, "ts": alert["ts"]}
        self.log("AGENTE FALOU " + json.dumps({k: alert.get(k) for k in ("event_id", "zone", "distance_cm", "text", "clip")}, ensure_ascii=False))
        # arbitragem de prioridade: PARE/FALHA cortam; resposta (VOZ/OLHAR) nunca é cortada por AVISO;
        # se outro áudio estiver tocando, o emit decide (toca agora, adia ou descarta). O Mac só toca se não houver página ativa.
        self.voice.emit(alert)
        return alert

    def look_now(self):
        """Modo 'Olhar agora' (câmera como motor principal): pede uma foto na hora e manda para o agente descrever o que está à frente."""
        with self.lock:
            if self.pending is not None:
                return {"ok": False, "error": "já existe uma captura em andamento"}
            lt = self.state.get("last_telemetry") or {}
            dist = self._sanitize_cm(lt.get("med")) if lt.get("zone") in ("PARE", "AVISO") else None
            eid = f"look-{int(time.time() * 1000)}"
            ev = {"device": "oculos-ia-bench", "zone": "OLHAR", "event_id": eid, "distance_cm": dist,
                  "raw_cm": None, "ms": lt.get("ms"), "ts": int(time.time()), "hub_ts": now_iso(),
                  "user_request": "Descreva em uma frase curta e prática o que está à minha frente."}
            if self.serial is None:
                return {"ok": False, "error": "placa não conectada"}
            self.pending = ev
            self.pending_agent[eid] = {"ev": ev, "zone": "OLHAR", "t": time.time()}
        t = threading.Timer(AGENT_FALLBACK_DELAY["OLHAR"] * max(self.cooldown_scale, 0.01), self._agent_fallback, args=(eid,))
        t.daemon = True
        t.start()
        self.log("OLHAR pedido " + eid)
        self.send_serial(b"c")
        return {"ok": True, "event_id": eid, "zone": "OLHAR", "distance_cm": dist}

    # ---------- modo conversa (/voice/listen + Hub.voice_ask) ----------
    def _latest_snapshot(self):
        p = os.path.join(self.out, "latest.jpg")
        return p if os.path.exists(p) else None

    def _arm_fallback(self, event_id, delay):
        t = threading.Timer(delay, self._agent_fallback, args=(event_id,))
        t.daemon = True
        t.start()

    def _fire_voice(self, ev, snapshot):
        res = self.fire(ev, snapshot)
        ok = bool((res or {}).get("ok"))
        if not ok:
            self._agent_fallback(ev["event_id"])
        return {"ok": ok, "event_id": ev["event_id"], "zone": "VOZ", "snapshot": snapshot, "trigger": res}

    def _voice_photo_timeout(self, ev):
        with self.lock:
            if self.pending is not ev:
                return  # a foto chegou a tempo (save_jpeg já disparou a pergunta)
            self.pending = None
        self.log(f"VOZ foto não chegou em {VOICE_PHOTO_WAIT:.1f}s → pergunta ao agente sem foto ({ev['event_id']})")
        res = self.fire(ev, None)
        if not (res or {}).get("ok"):
            self._agent_fallback(ev["event_id"])

    def voice_ask(self, text):
        """Pergunta falada (já transcrita): manda ao agente com foto fresca se a câmera estiver conectada."""
        text = " ".join((text or "").split())
        if not text:
            return {"ok": False, "error": "sem texto"}
        with self.lock:
            lt = self.state.get("last_telemetry") or {}
            dist = self._sanitize_cm(lt.get("med")) if lt.get("zone") in ("PARE", "AVISO") else None
            eid = f"voz-{int(time.time() * 1000)}"
            ev = {"device": "oculos-ia-bench", "zone": "VOZ", "event_id": eid, "user_text": text, "distance_cm": dist,
                  "raw_cm": None, "ms": lt.get("ms"), "ts": int(time.time()), "hub_ts": now_iso(),
                  "snapshot_fresh": False}
            capture = self.serial is not None and self.pending is None
            if capture:
                ev["snapshot_fresh"] = True
                self.pending = ev
            self.pending_agent[eid] = {"ev": ev, "zone": "VOZ", "t": time.time()}
        self._arm_fallback(eid, AGENT_FALLBACK_DELAY["VOZ"] * max(self.cooldown_scale, 0.01))
        self.log("VOZ pergunta recebida: " + json.dumps({"event_id": eid, "user_text": text, "distance_cm": dist, "foto_fresca": bool(capture)}, ensure_ascii=False))
        if capture:
            if self.send_serial(b"c"):
                t = threading.Timer(VOICE_PHOTO_WAIT, self._voice_photo_timeout, args=(ev,))
                t.daemon = True
                t.start()
                return {"ok": True, "event_id": eid, "zone": "VOZ", "photo": "pending"}
            with self.lock:
                if self.pending is ev:
                    self.pending = None
            ev["snapshot_fresh"] = False
        return self._fire_voice(ev, self._latest_snapshot())

    def send_serial(self, data):
        s = self.serial
        if s is None:
            return False
        try:
            with self.lock:
                s.write(data)
            return True
        except Exception as e:  # noqa: BLE001
            self.log(f"serial write erro: {e!r}")
            return False

    # ---------- imagem ----------
    def save_jpeg(self, data):
        with self.lock:
            ev = self.pending
        ts = int(time.time())
        name = f"snap-{ts}.jpg" if ev else "latest.jpg"
        path = os.path.join(self.out, name)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        rotated = False
        if self.rotate or self.enhance:
            try:
                rotated = process_snapshot(tmp, path, rotate=self.rotate, enhance=self.enhance)
            except Exception as e:  # noqa: BLE001
                self.log(f"SNAPSHOT rotação/melhoria falhou ({e}); mantendo original")
        if rotated:
            try:
                os.remove(tmp)
            except OSError:
                pass
        else:
            os.replace(tmp, path)
        # latest.jpg é sempre atualizado (inclusive nas fotos de evento/OLHAR/VOZ), para /latest.jpg e para o agente
        latest = os.path.join(self.out, "latest.jpg")
        if os.path.abspath(path) != os.path.abspath(latest):
            try:
                shutil.copyfile(path, latest + ".tmp")
                os.replace(latest + ".tmp", latest)
            except OSError as e:  # noqa: BLE001
                self.log(f"SNAPSHOT não atualizou latest.jpg: {e!r}")
        size = os.path.getsize(path)
        with self.lock:
            self.state["last_snapshot"] = {"path": path, "bytes": size, "raw_bytes": len(data), "ts": now_iso(),
                                           "rotated": rotated, "rotate": self.rotate, "enhanced": bool(self.enhance)}
        self.log(f"SNAPSHOT {path} ({size} bytes; raw={len(data)}; rot={self.rotate} rotated={rotated}) head={data[:2].hex()} tail={data[-2:].hex()}")
        if ev is not None:
            self.pending = None
            if ev.get("zone") == "AVISO":
                self.voice.resolve_aviso(ev, path)
            if self.jev is not None and self.agent_voice and ev.get("zone") in ("PARE", "AVISO"):
                # camada rápida: o Jev classifica a foto (~1 s) e o hub fala a frase curta pelo TTS local; LLM não é chamada
                self._spawn_jev(ev, path)
                return
            res = self.fire(ev, path)
            if self.agent_voice and ev.get("event_id") and not (res or {}).get("ok"):
                # a ponte recusou/limitou o disparo: não espera o timer, fala o clipe local de segurança
                self.log("Agente não pôde ser acionado agora → fallback local imediato")
                self._agent_fallback(ev["event_id"])

    # ---------- serial ----------
    def read_serial_forever(self, port, baud=115200):
        import serial  # pyserial (vem no venv do PlatformIO)

        ever = False
        while True:
            try:
                ser = serial.Serial(port, baud, timeout=0.2)
            except Exception as e:  # noqa: BLE001
                self.log(f"serial indisponível: {e!r}; nova tentativa em 2 s")
                time.sleep(2)
                continue
            self.serial = ser
            ser.dtr = False
            ser.rts = False
            self.log(f"serial aberta {port} @ {baud}")
            if ever:
                self.log("serial reconectada")
                self.voice.alert_external("Conexão restabelecida.", zone="OK", clip="reconectado.wav")
            ever = True
            buf = b""
            pending_img = None  # {"len": n}
            try:
                while True:
                    chunk = ser.read(4096)
                    if chunk:
                        buf += chunk
                    if pending_img is not None:
                        need = pending_img["len"] - len(buf)
                        if need > 0:
                            continue
                        data = buf[:pending_img["len"]]
                        buf = buf[pending_img["len"]:]
                        pending_img = None
                        self.save_jpeg(data)
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        text = line.decode("utf-8", "replace").rstrip("\r")
                        if not text:
                            continue
                        self.on_line(text)
                        if text.startswith("IMG_BEGIN "):
                            parts = text.split()
                            try:
                                n = int(parts[1])
                            except (ValueError, IndexError):
                                continue
                            pending_img = {"len": n}
                            break
            except Exception as e:  # noqa: BLE001 — cabo arrancado, placa resetada, etc.
                self.log(f"serial caiu: {e!r}; avisando e tentando reconectar")
                try:
                    ser.close()
                except Exception:  # noqa: BLE001
                    pass
                self.serial = None
                self.pending = None
                self.voice.alert_external("Atenção! Sem conexão com o sensor.")
                time.sleep(2)

    def on_line(self, text):
        if text.startswith("TEL "):
            kv = dict(p.split("=", 1) for p in text.split()[1:] if "=" in p)
            with self.lock:
                self.state["last_telemetry"] = {"zone": kv.get("zone"), "med": kv.get("med"), "bruta": kv.get("bruta"), "ms": kv.get("ms")}
            if self.agent_voice:
                self._track_zone_telemetry(kv)
            self.voice.on_telemetry(kv)
            return
        if text.startswith("EVENT "):
            try:
                self.handle_event(json.loads(text[6:]))
            except json.JSONDecodeError as e:
                self.log(f"EVENT inválido: {e} em {text[:160]}")
            return
        if text.startswith("CAM_OK"):
            self.state["cam"] = True
        if text.startswith("GLASSES_READY"):
            self.state["ready"] = True
        self.log("serial: " + text[:200])

    # ---------- HTTP (firmware Wi-Fi futuro) ----------
    def serve_http(self, host, port):
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.startswith("/phone"):
                    self._send(200, PHONE_HTML.encode("utf-8"), "text/html; charset=utf-8")
                elif self.path.startswith("/voice-agent/"):
                    name = os.path.basename(self.path.split("?", 1)[0])
                    p = os.path.join(hub.agent_dir, name)
                    if name.startswith("agent-") and name.endswith(".wav") and os.path.exists(p):
                        self._send(200, open(p, "rb").read(), "audio/wav")
                    else:
                        self._send(404, b'{"error":"audio do agente nao encontrado"}')
                elif self.path.startswith("/voice/"):
                    name = os.path.basename(self.path.split("?", 1)[0])
                    p = os.path.join(VOICE_DIR, name)
                    if name in CLIP_TEXTS and os.path.exists(p):
                        self._send(200, open(p, "rb").read(), "audio/wav")
                    else:
                        self._send(404, b'{"error":"clipe desconhecido"}')
                elif self.path.startswith("/events-stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    cid = None
                    try:
                        qs = parse_qs(urlparse(self.path).query)
                        cid = (qs.get("cid") or [None])[0]
                    except Exception:  # noqa: BLE001
                        cid = None
                    q = hub.voice.subscribe(cid)  # com cid, esta página vira a "voz ativa" (as outras e o Mac ficam mudos)
                    hub.on_voice_client(1)  # "Ligar voz": garante o microfone do Mac ouvindo
                    hub.voice_listener._set_state(hub.voice_listener.state)  # manda o estado atual já para a página nova
                    try:
                        self.wfile.write(b": conectado\n\n")
                        self.wfile.flush()
                        while True:
                            try:
                                item = q.get(timeout=12)
                                msg = b"data: " + json.dumps(item, ensure_ascii=False).encode("utf-8") + b"\n\n"
                            except queue.Empty:
                                msg = b": ping\n\n"
                            self.wfile.write(msg)
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        hub.voice.unsubscribe(q)
                        hub.on_voice_client(-1)
                elif self.path == "/status":
                    with hub.lock:
                        b = json.dumps(hub.state, ensure_ascii=False).encode()
                    self._send(200, b)
                elif self.path.startswith("/latest.jpg"):
                    p = os.path.join(hub.out, "latest.jpg")
                    if os.path.exists(p):
                        self._send(200, open(p, "rb").read(), "image/jpeg")
                    else:
                        self._send(404, b'{"error":"sem foto ainda"}')
                else:
                    self._send(404, b'{"error":"use /status ou /latest.jpg"}')

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(n) if n else b""
                if self.path == "/event":
                    try:
                        ev = json.loads(body.decode())
                    except ValueError:
                        self._send(400, b'{"error":"json invalido"}')
                        return
                    threading.Thread(target=hub.handle_event, args=(ev, False), daemon=True).start()
                    self._send(202, b'{"accepted":true}')
                elif self.path == "/snapshot":
                    if body[:2] == b"\xff\xd8":
                        hub.save_jpeg(body)
                        self._send(200, b'{"saved":true}')
                    else:
                        self._send(400, b'{"error":"nao e JPEG"}')
                elif self.path == "/look":
                    res = hub.look_now()
                    self._send(200 if res.get("ok") else 409, json.dumps(res, ensure_ascii=False).encode())
                elif self.path == "/mode":
                    try:
                        payload = json.loads(body.decode("utf-8")) if body else {}
                    except ValueError:
                        self._send(400, b'{"error":"json invalido"}')
                        return
                    res = hub.set_mode(payload.get("mode"))
                    self._send(200 if res.get("ok") else 400, json.dumps(res, ensure_ascii=False).encode())
                elif self.path == "/voice/listen":
                    try:
                        payload = json.loads(body.decode("utf-8")) if body else {}
                    except ValueError:
                        self._send(400, b'{"error":"json invalido"}')
                        return
                    if payload.get("on"):
                        res = hub.voice_listener.start()
                    else:
                        res = hub.voice_listener.stop()
                    res["state"] = hub.voice_listener.state
                    if hub.voice_listener.last_error and hub.voice_listener.state == "error":
                        res["error"] = hub.voice_listener.last_error
                    self._send(200, json.dumps(res, ensure_ascii=False).encode())
                elif self.path == "/say":
                    try:
                        payload = json.loads(body.decode("utf-8"))
                    except ValueError:
                        self._send(400, b'{"error":"json invalido"}')
                        return
                    alert = hub.agent_say(payload)
                    self._send(200, json.dumps({"ok": True, "clip": alert.get("clip"), "zone": alert.get("zone")}).encode())
                else:
                    self._send(404, b'{"error":"rota desconhecida"}')

        srv = ThreadingHTTPServer((host, port), H)
        self.log(f"HTTP na porta {port} (status, latest.jpg, /phone, POST /event, /snapshot, /look, /voice/listen, /say)")
        srv.serve_forever()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="auto", help="porta serial (auto = primeira /dev/cu.usbmodem*)")
    ap.add_argument("--http-port", type=int, default=8787, help="porta do servidor HTTP/phone (0 = desliga; padrão 8787)")
    ap.add_argument("--out-dir", default=os.path.join(HERE, "out"))
    ap.add_argument("--no-trigger", action="store_true", help="não chama o agente/ponte (dry-run)")
    ap.add_argument("--no-voice-mac", action="store_true", help="não fala no Mac (a página /phone continua funcionando)")
    ap.add_argument("--vision-gate", action="store_true", help="experimental: AVISO só é falado se a visão local confirmar (PARE/FALHA falam direto; falha = alerta)")
    ap.add_argument("--agent-voice", action="store_true", help="o agente decide e gera o áudio (POST /say); clipes locais viram só fallback de segurança")
    ap.add_argument("--rotate", type=int, default=180, choices=[0, 90, 180, 270], help="rotação aplicada à foto da câmera (graus no sentido horário; padrão 180 = câmera montada de cabeça para baixo)")
    ap.add_argument("--no-enhance", action="store_true", help="não clareia/corrige a foto escura da OV5640 (só rotaciona)")
    ap.add_argument("--voice-input", default=VOICE_INPUT, help="dispositivo CoreAudio de entrada do modo conversa (padrão: default = microfone padrão do Mac)")
    ap.add_argument("--whisper-model", default=WHISPER_MODEL, help="modelo ggml do whisper.cpp (reserva quando o Parakeet devolve vazio)")
    ap.add_argument("--no-parakeet", action="store_true", help="não usa o Parakeet; fica só no whisper.cpp")
    ap.add_argument("--no-local-tts", action="store_true", help="não gera voz local para comandos; usa a voz do sistema (say/speechSynthesis)")
    ap.add_argument("--no-voice-always", action="store_true", help="microfone só liga com a página /phone em 'Ligar voz' (padrão: escuta contínua desde o boot)")
    ap.add_argument("--no-serial", action="store_true", help="não abre a porta serial: sobe só o HTTP (útil para demo/testes com POST /event e POST /say)")
    ap.add_argument("--no-jev", action="store_true", help="não usa o Jev (camada rápida via Vercel AI Gateway) mesmo com chave configurada")
    ap.add_argument("--mode", choices=["andando", "parado"], default=None, help="modo inicial: andando (avisos automáticos do sonar) ou parado (trabalho sentado: sonar não fala sozinho; OLHAR/VOZ continuam)")
    ap.add_argument("--simulate", metavar="JSON", help="injeta um evento sintético e sai")
    a = ap.parse_args()

    hub = Hub(a.out_dir, trigger=not a.no_trigger, mac_voice=not a.no_voice_mac, vision_gate=a.vision_gate, agent_voice=a.agent_voice,
              rotate=a.rotate, enhance=not a.no_enhance, voice_input=a.voice_input, whisper_model=a.whisper_model,
              use_parakeet=not a.no_parakeet, use_local_tts=not a.no_local_tts, voice_always=not a.no_voice_always, use_jev=not a.no_jev, mode=a.mode)
    if a.simulate:
        hub.handle_event(json.loads(a.simulate), allow_snapshot_request=False)
        return 0
    if hub.voice_always:
        hub.voice_listener.start()  # escuta contínua: o usuário fala quando quiser, sem precisar abrir página nem tocar botão
    if a.http_port:
        threading.Thread(target=hub.serve_http, args=("", a.http_port), daemon=True).start()
    if a.no_serial:
        print("modo --no-serial: HTTP na porta %d (Ctrl+C para sair)" % a.http_port, flush=True)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\nencerrado pelo usuário")
        return 0
    port = a.port
    if port == "auto":
        # macOS: /dev/cu.usbmodem* (USB nativo da ESP32-S3); Linux: /dev/ttyACM* ou /dev/ttyUSB*
        ports = []
        for pat in ("/dev/cu.usbmodem*", "/dev/ttyACM*", "/dev/ttyUSB*"):
            ports.extend(sorted(glob.glob(pat)))
        if not ports:
            print("ERRO: nenhuma placa serial encontrada (/dev/cu.usbmodem*, /dev/ttyACM*, /dev/ttyUSB*) — a placa está ligada?")
            return 2
        port = ports[0]
    try:
        hub.read_serial_forever(port)
    except KeyboardInterrupt:
        print("\nencerrado pelo usuário")
    return 0


if __name__ == "__main__":
    sys.exit(main())
