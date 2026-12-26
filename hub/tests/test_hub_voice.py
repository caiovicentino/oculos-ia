#!/usr/bin/env python3
"""Testes do hub dos Óculos IA: rotação da foto, modo conversa (VAD + transcrição + agente), fallback de VOZ,
arbitragem de prioridade do áudio e AVISO sem repetição.

Rodar (dentro de hub/):  python3 -m unittest discover -s tests -v
Precisa de ffmpeg no PATH para gerar o JPEG sintético dos testes de rotação/eventos (os demais usam só stdlib).
Teste opcional do Parakeet: defina SHERPA_ONNX_ADDON, PARAKEET_MODEL_DIR e OCULOS_TEST_VOICE_WAV.
"""
import json
import os
import queue
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import relay  # noqa: E402

os.environ["OCULOS_JEV"] = "0"  # testes nunca chamam o gateway de verdade; o teste do Jev injeta um cliente falso

SAMPLE_WAV = os.path.join(ROOT, "voice", "voz_falhou.wav")


def make_test_jpeg(path, w=800, h=600):
    """JPEG sintético (barras de teste do ffmpeg) — o repositório não traz fotos reais."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={w}x{h}",
                        "-frames:v", "1", "-q:v", "4", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return path if r.returncode == 0 and os.path.exists(path) and os.path.getsize(path) > 100 else None


def write_exec(path, text):
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


FAKE_SOX = r'''#!%(py)s
import math, struct, sys, time
out = sys.stdout.buffer
sr = 16000
time.sleep(0.5)  # deixa o teste zerar o período de graça (clipe "conectado")
def frame(amp, freq=0.0, phase=0.0):
    vals = []
    for i in range(1600):
        if freq:
            v = amp * math.sin(2 * math.pi * freq * (i / sr) + phase)
        else:
            v = amp if (i %% 2 == 0) else -amp
        vals.append(int(max(-32768, min(32767, v))))
    return struct.pack('<1600h', *vals)
# 0,6 s de ruído de fundo (~-57 dB), 1,1 s de "fala" (seno 220 Hz), 1,3 s de silêncio
for _ in range(6):
    out.write(frame(45)); out.flush(); time.sleep(0.02)
for i in range(11):
    out.write(frame(2200, 220.0, i * 0.4)); out.flush(); time.sleep(0.02)
for _ in range(13):
    out.write(frame(40)); out.flush(); time.sleep(0.02)
time.sleep(60)
''' % {"py": sys.executable}

FAKE_WHISPER = r'''#!%(py)s
print(" Me conte uma curiosidade sobre o fundo do mar. ")
''' % {"py": sys.executable}


class FakeSerial:
    def __init__(self):
        self.written = []

    def write(self, data):
        self.written.append(data)
        return len(data)


class TestRotation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.sample_jpg = make_test_jpeg(os.path.join(cls._tmp.name, "sample.jpg"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        if not self.sample_jpg:
            self.skipTest("ffmpeg não disponível para gerar o JPEG sintético")

    def test_rotate_filter(self):
        self.assertEqual(relay.rotate_filter(180), "hflip,vflip")
        self.assertEqual(relay.rotate_filter(90), "transpose=1")
        self.assertEqual(relay.rotate_filter(270), "transpose=2")
        self.assertEqual(relay.rotate_filter(0), "")

    def test_save_jpeg_rotates_and_updates_latest(self):
        raw = open(self.sample_jpg, "rb").read()
        with tempfile.TemporaryDirectory() as d:
            hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=180, enhance=True)
            hub.save_jpeg(raw)
            latest = os.path.join(d, "latest.jpg")
            self.assertTrue(os.path.exists(latest))
            out = open(latest, "rb").read()
            self.assertTrue(out.startswith(b"\xff\xd8"))
            self.assertNotEqual(out, raw)  # pixels girados/realçados
            dims = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", latest],
                                  capture_output=True, text=True).stdout.strip()
            self.assertEqual(dims, "800,600")  # rotação de 180° mantém paisagem
            self.assertTrue(hub.state["last_snapshot"]["rotated"])
            # uma foto de evento (snap-*.jpg) também atualiza latest.jpg
            hub.pending = {"event_id": "ev-1", "zone": "OLHAR", "distance_cm": 42}
            hub.save_jpeg(raw)
            snaps = [f for f in os.listdir(d) if f.startswith("snap-")]
            self.assertEqual(len(snaps), 1)
            self.assertEqual(open(latest, "rb").read(), open(os.path.join(d, snaps[0]), "rb").read())
            self.assertEqual(hub.state["last_snapshot"]["rotated"], True)

    def test_rotation_can_be_disabled(self):
        raw = open(self.sample_jpg, "rb").read()
        with tempfile.TemporaryDirectory() as d:
            hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False)
            hub.save_jpeg(raw)
            self.assertEqual(open(os.path.join(d, "latest.jpg"), "rb").read(), raw)
            self.assertFalse(hub.state["last_snapshot"]["rotated"])


class TestVoiceAsk(unittest.TestCase):
    def make_hub(self, d, fire_ok=True):
        hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False)
        calls = []

        def fake_fire(ev, snapshot=None):
            calls.append({"ev": dict(ev), "snapshot": snapshot})
            return {"ok": fire_ok, "dry_run": fire_ok, "status": 202 if fire_ok else 429}

        hub.fire = fake_fire
        return hub, calls

    def test_voice_ask_without_serial_uses_latest_snapshot_and_agent_say_answers(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            latest = os.path.join(d, "latest.jpg")
            open(latest, "wb").write(b"\xff\xd8fake")
            hub.serial = None
            with hub.lock:
                hub.state["last_telemetry"] = {"zone": "AVISO", "med": "42.5"}
            res = hub.voice_ask("O que tem na minha frente?")
            self.assertTrue(res["ok"])
            self.assertEqual(len(calls), 1)
            ev = calls[0]["ev"]
            self.assertEqual(ev["zone"], "VOZ")
            self.assertEqual(ev["user_text"], "O que tem na minha frente?")
            self.assertEqual(ev["distance_cm"], 42.5)
            self.assertEqual(calls[0]["snapshot"], latest)
            self.assertFalse(ev["snapshot_fresh"])
            q = hub.voice.subscribe("page-teste")
            alert = hub.agent_say({"event_id": ev["event_id"], "zone": "VOZ", "text": "Tem uma cadeira de escritório à sua frente.",
                                   "audio_path": SAMPLE_WAV})
            self.assertEqual(alert["zone"], "VOZ")
            self.assertTrue(alert["clip"].startswith("/voice-agent/agent-voz-"))
            self.assertTrue(os.path.exists(os.path.join(hub.agent_dir, os.path.basename(alert["clip"]))))
            got = q.get(timeout=1)
            self.assertEqual(got["type"], "alert")
            self.assertEqual(got["text"], "Tem uma cadeira de escritório à sua frente.")
            self.assertEqual(hub.state["last_agent_audio"]["zone"], "VOZ")
            self.assertNotIn(ev["event_id"], hub.pending_agent)

    def test_voice_ask_asks_fresh_photo_and_fires_when_it_arrives(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            hub.serial = FakeSerial()
            res = hub.voice_ask("o que é isso?")
            self.assertTrue(res["ok"])
            self.assertEqual(hub.serial.written, [b"c"])  # pediu foto à câmera
            self.assertEqual(len(calls), 0)  # ainda não disparou: espera a foto
            jpg = make_test_jpeg(os.path.join(d, "synthetic.jpg"))
            if not jpg:
                self.skipTest("ffmpeg não disponível para gerar o JPEG sintético")
            hub.save_jpeg(open(jpg, "rb").read())
            self.assertEqual(len(calls), 1)
            ev = calls[0]["ev"]
            self.assertEqual(ev["zone"], "VOZ")
            self.assertTrue(ev["snapshot_fresh"])
            self.assertTrue(calls[0]["snapshot"].startswith(os.path.join(d, "snap-")))
            self.assertIsNone(hub.pending)
            meta = hub.state["last_snapshot"]
            self.assertEqual(meta["bytes"], os.path.getsize(calls[0]["snapshot"]))

    def test_voice_fallback_when_trigger_refused(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d, fire_ok=False)
            q = hub.voice.subscribe("page-teste")
            res = hub.voice_ask("me ajuda?")
            self.assertFalse(res["ok"])
            got = q.get(timeout=1)
            self.assertEqual(got["type"], "alert")
            self.assertEqual(got["zone"], "VOZ")
            self.assertEqual(got["clip"], "/voice/voz_falhou.wav")
            self.assertTrue(got["fallback"])
            self.assertEqual(got["text"], relay.CLIP_TEXTS["voz_falhou.wav"])
            self.assertNotIn(res["event_id"], hub.pending_agent)

    def test_clean_text_filters_blank_audio(self):
        self.assertEqual(relay.VoiceListener.clean_text("[BLANK_AUDIO]"), "")
        self.assertEqual(relay.VoiceListener.clean_text("  (música) "), "")
        self.assertEqual(relay.VoiceListener.clean_text("  ...  "), "")
        self.assertEqual(relay.VoiceListener.clean_text(" Que horas são agora? "), "Que horas são agora?")


class TestVoiceListenerPipeline(unittest.TestCase):
    def test_fake_mic_utterance_transcribed_and_sent_to_agent(self):
        with tempfile.TemporaryDirectory() as d:
            fake_sox = os.path.join(d, "fake_sox")
            fake_whisper = os.path.join(d, "fake_whisper")
            write_exec(fake_sox, FAKE_SOX)
            write_exec(fake_whisper, FAKE_WHISPER)
            hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False)
            hub.voice_listener.sox_bin = fake_sox
            hub.voice_listener.whisper_bin = fake_whisper
            hub.voice_listener.model = __file__  # só precisa existir; o whisper é falso
            hub.voice_listener.start_grace = 0.0  # o fake sox começa a falar já; sem esperar o clipe de conexão
            got_text = []
            called = threading.Event()
            listener = hub.voice_listener

            def fake_ask(text):
                got_text.append(text)
                listener.stop()  # não deixa o fake sox emitir a mesma fala de novo
                called.set()
                return {"ok": False, "error": "teste"}

            hub.voice_ask = fake_ask
            q = hub.voice.subscribe("page-teste")
            res = listener.start()
            self.assertTrue(res["ok"])
            self.assertTrue(called.wait(12), "o pipeline de voz não chamou o agente a tempo")
            states = []
            while True:
                try:
                    states.append(q.get_nowait())
                except queue.Empty:
                    break
            self.assertEqual(got_text, ["Me conte uma curiosidade sobre o fundo do mar."])
            kinds = [(s.get("type"), s.get("state")) for s in states if s.get("type") == "voice_state"]
            for expected in ("starting", "listening", "hearing", "transcribing", "thinking"):
                self.assertIn(expected, [st for _, st in kinds], f"estado {expected} não emitido: {kinds}")
            thinking = [s for s in states if s.get("type") == "voice_state" and s.get("state") == "thinking"][0]
            self.assertEqual(thinking["transcript"], "Me conte uma curiosidade sobre o fundo do mar.")
            wavs = [f for f in os.listdir(os.path.join(d, "voice_in")) if f.endswith(".wav")]
            self.assertEqual(len(wavs), 1)
            with relay.wave.open(os.path.join(d, "voice_in", wavs[0]), "rb") as w:
                self.assertEqual(w.getframerate(), 16000)
                self.assertEqual(w.getnchannels(), 1)
                self.assertGreater(w.getnframes() / 16000.0, 1.0)  # pegou pré-roll + fala + silêncio final
            listener.stop()
            self.assertEqual(listener.state, "off")

    def test_mic_pauses_while_agent_thinks_and_resumes_after_voice_answer(self):
        with tempfile.TemporaryDirectory() as d:
            fake_sox = os.path.join(d, "fake_sox")
            fake_whisper = os.path.join(d, "fake_whisper")
            counter = os.path.join(d, "spawns.txt")
            src = FAKE_SOX.replace("out = sys.stdout.buffer", "open(%r, 'a').write('spawn\\n')\nout = sys.stdout.buffer" % counter)
            write_exec(fake_sox, src)
            write_exec(fake_whisper, FAKE_WHISPER)
            hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False)
            listener = hub.voice_listener
            listener.sox_bin = fake_sox
            listener.whisper_bin = fake_whisper
            listener.model = __file__
            listener.start_grace = 0.0
            called = threading.Event()
            texts = []

            def fake_ask(text):
                texts.append(text)
                called.set()
                return {"ok": True, "event_id": "voz-teste", "zone": "VOZ", "photo": "pending"}  # estado fica "thinking"

            hub.voice_ask = fake_ask
            listener.start()
            self.assertTrue(called.wait(12), "não transcreveu/chamou o agente")
            time.sleep(0.9)
            # enquanto "thinking", o sox não é reaberto: continua só 1 processo de captura
            self.assertEqual(listener.state, "thinking")
            self.assertEqual(open(counter).read().count("spawn"), 1)
            self.assertEqual(len([f for f in os.listdir(os.path.join(d, "voice_in")) if f.endswith(".wav")]), 1)
            # chega a resposta falada do agente (VOZ): o hub volta a ouvir e reabre o microfone
            hub.voice_listener.on_alert({"type": "alert", "zone": "VOZ", "text": "Pronto.", "clip": None}, 0.2)
            deadline = time.time() + 4
            while time.time() < deadline and open(counter).read().count("spawn") < 2:
                time.sleep(0.05)
            self.assertEqual(listener.state, "listening")
            self.assertEqual(open(counter).read().count("spawn"), 2)
            self.assertTrue(listener.suppress_until > time.time())  # fica mudo enquanto a resposta toca
            listener.stop()
            self.assertEqual(texts, ["Me conte uma curiosidade sobre o fundo do mar."])


class TestVoiceCommands(unittest.TestCase):
    def test_match_voice_command(self):
        cases = {
            "Tá ouvindo?": "ping",            # transcrição real do usuário (Parakeet)
            "Consegue ouvir?": "ping",
            "Tô ouvindo": "ping",
            "Olhar agora": "olhar",
            "Olha agora pra mim": "olhar",
            "O que tem na minha frente?": "olhar",
            "O que é isso?": "olhar",
            "Você consegue ver a câmera?": "olhar",   # fala real do usuário no teste ao vivo
            "Consegue enxergar agora?": "olhar",
            "Então, por exemplo, o que é que tem agora na frente aqui agora?": "olhar",
            "Descreva a cena": "olhar",
            "Qual é a distância?": "distancia",
            "A que distância está o obstáculo?": "distancia",
            "Tem alguma coisa na frente?": "distancia",
            "Que horas são?": "hora",
            "Repete isso": "repetir",
            "O que você disse?": "repetir",
            "Silêncio": "silenciar",
            "Para de falar": "silenciar",
            "Ajuda": "ajuda",
            "O que você pode fazer?": "ajuda",
        }
        for text, expected in cases.items():
            self.assertEqual(relay.match_voice_command(text), expected, f"frase: {text}")
        # perguntas abertas seguem para o agente (não são comando local)
        for text in ["Me conte uma curiosidade sobre o fundo do mar.", "Qual é a capital da França?",
                     "Quem descobriu o Brasil?", "Está tudo bem?", "Pode me ajudar com uma dúvida?", ""]:
            self.assertIsNone(relay.match_voice_command(text), f"não deveria ser comando: {text}")
        # ruídos/interjeições não viram pergunta para a nuvem
        for noise in ["Uh", "Hmm", "Ah", "ahn", "...", "É"]:
            self.assertTrue(relay.VoiceListener.is_noise_text(noise), f"deveria ignorar: {noise!r}")
        for real in ["Tá ouvindo?", "Olhar agora", "O que tem na minha frente?"]:
            self.assertFalse(relay.VoiceListener.is_noise_text(real), f"não é ruído: {real!r}")

    def test_local_commands_answer_without_cloud(self):
        with tempfile.TemporaryDirectory() as d:
            hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False, use_local_tts=False)
            q = hub.voice.subscribe("page-teste")
            # ping
            self.assertTrue(hub.run_local_command("ping"))
            a = q.get(timeout=1)
            self.assertEqual(a["type"], "alert")
            self.assertEqual(a["zone"], "VOZ")
            self.assertTrue(a["local"])
            self.assertEqual(a["intent"], "ping")
            self.assertIn("ouvindo", relay.normalize_voice_text(a["text"]))
            # hora
            self.assertTrue(hub.run_local_command("hora"))
            a = q.get(timeout=1)
            self.assertEqual(a["intent"], "hora")
            self.assertRegex(relay.normalize_voice_text(a["text"]), r"^(sao|e) .*(horas?|meia noite).*(minutos|ponto)?")
            # distância pelo sonar (PARE 42,5 cm)
            with hub.lock:
                hub.state["last_telemetry"] = {"zone": "PARE", "med": "42.5"}
            self.assertTrue(hub.run_local_command("distancia"))
            a = q.get(timeout=1)
            self.assertEqual(a["intent"], "distancia")
            self.assertIn("42 centímetros", a["text"])
            with hub.lock:
                hub.state["last_telemetry"] = {"zone": "LIVRE", "med": "-"}
            hub.run_local_command("distancia")
            a = q.get(timeout=1)
            self.assertIn("Nada ao alcance", a["text"])
            # ajuda
            hub.run_local_command("ajuda")
            a = q.get(timeout=1)
            self.assertIn("olhar agora", relay.normalize_voice_text(a["text"]))
            # repetir a última resposta
            with hub.lock:
                hub.state["last_agent_audio"] = {"text": "Tem uma cadeira à sua frente.", "clip": None}
            hub.run_local_command("repetir")
            a = q.get(timeout=1)
            self.assertEqual(a["intent"], "repetir")
            self.assertEqual(a["text"], "Tem uma cadeira à sua frente.")
            # silenciar: manda cmd stop_audio e não fala nada
            hub.run_local_command("silenciar")
            a = q.get(timeout=1)
            self.assertEqual(a["type"], "cmd")
            self.assertEqual(a["action"], "stop_audio")
            # olhar agora: chama look_now (pede foto 'c') e responde localmente "Olhando agora."
            hub.serial = FakeSerial()
            self.assertTrue(hub.run_local_command("olhar"))
            a = q.get(timeout=1)
            self.assertEqual(a["intent"], "olhar")
            self.assertEqual(a["text"], "Olhando agora.")
            self.assertEqual(hub.serial.written, [b"c"])
            self.assertEqual(hub.pending.get("zone"), "OLHAR")
            with hub.lock:
                hub.pending = None
                hub.pending_agent.clear()

    def test_voice_command_is_handled_locally_and_not_sent_to_agent(self):
        with tempfile.TemporaryDirectory() as d:
            fake_sox = os.path.join(d, "fake_sox")
            fake_whisper = os.path.join(d, "fake_whisper")
            write_exec(fake_sox, FAKE_SOX)
            write_exec(fake_whisper, FAKE_WHISPER.replace("Me conte uma curiosidade sobre o fundo do mar.", "Tô ouvindo?"))
            hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False, use_local_tts=False)
            listener = hub.voice_listener
            listener.sox_bin = fake_sox
            listener.whisper_bin = fake_whisper
            listener.model = __file__
            listener.start_grace = 0.0
            asked = []
            hub.voice_ask = lambda text: asked.append(text) or {"ok": True}
            q = hub.voice.subscribe("page-teste")
            listener.start()
            answer = None
            deadline = time.time() + 12
            while time.time() < deadline:
                try:
                    msg = q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if msg.get("type") == "alert" and msg.get("zone") == "VOZ":
                    answer = msg
                    break
            listener.stop()
            self.assertIsNotNone(answer, "comando local não respondeu")
            self.assertTrue(answer.get("local"))
            self.assertEqual(answer.get("intent"), "ping")
            self.assertIn("Pode falar", answer["text"])
            self.assertEqual(asked, [], "comando local não deve ir para o agente/nuvem")


class TestPlaybackExclusive(unittest.TestCase):
    def test_only_one_output_plays(self):
        with tempfile.TemporaryDirectory() as d:
            hub = relay.Hub(d, trigger=False, mac_voice=True, rotate=0, enhance=False, use_parakeet=False, use_local_tts=False)
            calls = []
            orig = relay.subprocess.Popen

            class FakeProc:
                def __init__(self, cmd, **kw):
                    self.cmd = cmd
                    self.returncode = None
                    calls.append(cmd)

                def poll(self):
                    return self.returncode

                def terminate(self):
                    self.returncode = -15

                def wait(self, timeout=None):
                    return self.returncode

                def kill(self):
                    self.returncode = -9

            relay.subprocess.Popen = lambda cmd, **kw: FakeProc(cmd, **kw)
            try:
                # sem página conectada: o Mac fala
                hub.voice._emit({"type": "alert", "zone": "AVISO", "text": "Atenção.", "clip": "/voice/aviso.wav"})
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][0], "afplay")
                self.assertTrue(calls[0][1].endswith("voice/aviso.wav"))
                # página A conecta: ela é a voz ativa; o Mac fica MUDO (antes tocava junto = voz dobrada)
                qa = hub.voice.subscribe("A")
                calls.clear()
                hub.voice._emit({"type": "alert", "zone": "AVISO", "text": "Atenção.", "clip": "/voice/aviso.wav"})
                self.assertEqual(calls, [], "Mac não deveria tocar com página ativa conectada")
                a = qa.get(timeout=1)
                self.assertEqual(a.get("target"), "A")
                # página B conecta: A recebe stop_audio; só B toca
                qb = hub.voice.subscribe("B")
                stop_a = qa.get(timeout=1)
                stop_b = qb.get(timeout=1)
                self.assertEqual((stop_a["type"], stop_a["action"], stop_a["target"]), ("cmd", "stop_audio", "A"))
                self.assertEqual(stop_b["target"], "A")
                hub.voice._emit({"type": "alert", "zone": "AVISO", "text": "Oi.", "clip": None})
                b = qb.get(timeout=1)
                a = qa.get(timeout=1)
                self.assertEqual(b.get("target"), "B")
                self.assertEqual(a.get("target"), "B")
                self.assertTrue(hub.voice.has_audio_clients())
                # B desconecta: A volta a ser a ativa
                hub.voice.unsubscribe(qb)
                hub.voice._emit({"type": "alert", "zone": "AVISO", "text": "Oi.", "clip": None})
                a = qa.get(timeout=1)
                self.assertEqual(a.get("target"), "A")
                # A desconecta: o Mac volta a falar
                hub.voice.unsubscribe(qa)
                self.assertFalse(hub.voice.has_audio_clients())
                calls.clear()
                hub.voice._emit({"type": "alert", "zone": "AVISO", "text": "Oi.", "clip": None})
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][0], "say")
            finally:
                relay.subprocess.Popen = orig

    def test_voice_always_keeps_listening_without_pages(self):
        with tempfile.TemporaryDirectory() as d:
            hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False, use_local_tts=False, voice_always=True)
            started, stopped = [], []
            hub.voice_listener.start = lambda: started.append(1) or {"ok": True}
            hub.voice_listener.stop = lambda: stopped.append(1) or {"ok": True}
            hub.on_voice_client(1)
            self.assertEqual(len(started), 1)
            hub.on_voice_client(-1)
            self.assertEqual(stopped, [], "escuta contínua não pode desligar quando a página some")
            hub2 = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False, use_local_tts=False, voice_always=False)
            s2, t2 = [], []
            hub2.voice_listener.start = lambda: s2.append(1) or {"ok": True}
            hub2.voice_listener.stop = lambda: t2.append(1) or {"ok": True}
            hub2.on_voice_client(1)
            hub2.on_voice_client(-1)
            self.assertEqual(len(s2), 1)
            self.assertEqual(len(t2), 1)


class TestParakeetSameModel(unittest.TestCase):
    """Teste opcional com o modelo real (roda só com SHERPA_ONNX_ADDON + PARAKEET_MODEL_DIR + OCULOS_TEST_VOICE_WAV)."""

    ADDON = os.environ.get("SHERPA_ONNX_ADDON", "")
    MODEL_DIR = os.environ.get("PARAKEET_MODEL_DIR", "")
    SAMPLE = os.environ.get("OCULOS_TEST_VOICE_WAV", "")

    @unittest.skipUnless(ADDON and os.path.exists(ADDON) and MODEL_DIR and os.path.isdir(MODEL_DIR),
                         "runtime/modelo do Parakeet não disponível (defina SHERPA_ONNX_ADDON e PARAKEET_MODEL_DIR)")
    def test_real_speech_transcription_with_parakeet(self):
        if not (self.SAMPLE and os.path.exists(self.SAMPLE)):
            self.skipTest("defina OCULOS_TEST_VOICE_WAV com um WAV 16 kHz mono de uma fala curta em pt-BR")
        os.environ.setdefault("GLASSES_PARAKEET_ADDON", self.ADDON)
        os.environ.setdefault("GLASSES_PARAKEET_MODEL", self.MODEL_DIR)
        with tempfile.TemporaryDirectory() as d:
            hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_local_tts=False)
            listener = hub.voice_listener
            try:
                text = listener.transcribe(self.SAMPLE)
            finally:
                if listener.parakeet is not None:
                    listener.parakeet._kill_locked()
            self.assertEqual(listener.last_engine, "parakeet")
            self.assertGreaterEqual(len(relay.normalize_voice_text(text).split()), 1, "transcrição vazia")


def make_wav(path, seconds, rate=24000):
    """WAV silencioso de duração conhecida, para os testes de arbitragem de áudio."""
    with relay.wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return path


class TestAudioArbitration(unittest.TestCase):
    """A resposta ao usuário (VOZ/OLHAR) toca até o fim; AVISO não a interrompe; PARE/FALHA ainda interrompem tudo."""

    def make_hub(self, d):
        hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False,
                        use_local_tts=False, agent_voice=True)
        hub.voice.AUDIO_START_MARGIN = 0.05
        return hub

    def add_pending(self, hub, event_id, zone, cm=None):
        ev = {"zone": zone, "event_id": event_id}
        if cm is not None:
            ev["distance_cm"] = cm
        hub.pending_agent[event_id] = {"ev": ev, "zone": zone, "t": time.time()}

    def test_aviso_fallback_waits_for_olhar_answer_to_finish(self):
        with tempfile.TemporaryDirectory() as d:
            hub = self.make_hub(d)
            wav = make_wav(os.path.join(d, "answer.wav"), 0.5)
            q = hub.voice.subscribe("page-teste")
            self.add_pending(hub, "look-1", "OLHAR")
            hub.agent_say({"event_id": "look-1", "zone": "OLHAR", "text": "Vejo um monitor com gráficos à sua frente.",
                           "audio_path": wav})
            first = q.get(timeout=1)
            self.assertEqual(first["zone"], "OLHAR")
            self.assertTrue(hub.voice.is_playing())
            # AVISO (fallback local) chega no meio da resposta: NÃO pode cortá-la
            self.add_pending(hub, "av-1", "AVISO", 136.0)
            hub._agent_fallback("av-1")
            with self.assertRaises(queue.Empty):
                q.get(timeout=0.15)
            self.assertTrue(hub.voice.is_playing(), "a resposta deve continuar tocando")
            self.assertIsNotNone(hub.voice.pending_deferred())
            # quando a resposta termina, o AVISO adiado fala (uma vez, com o clipe local)
            nxt = q.get(timeout=2)
            self.assertEqual(nxt["zone"], "AVISO")
            self.assertTrue(nxt.get("fallback"))
            self.assertEqual(nxt["clip"], "/voice/aviso.wav")

    def test_local_reply_preempts_aviso_and_aviso_waits_for_reply(self):
        with tempfile.TemporaryDirectory() as d:
            hub = self.make_hub(d)
            q = hub.voice.subscribe("page-teste")
            hub.voice._emit(relay.Voice.make_alert("AVISO", 140.0))
            a = q.get(timeout=1)
            self.assertEqual(a["zone"], "AVISO")
            self.assertTrue(hub.voice.is_playing())
            # resposta ao usuário interrompe o AVISO em curso
            hub.local_say("Olhando agora.", intent="olhar", clip_url="/voice/reconectado.wav")
            b = q.get(timeout=1)
            self.assertEqual((b["zone"], b["text"], b["intent"]), ("VOZ", "Olhando agora.", "olhar"))
            # outro AVISO durante a resposta fica adiado, não corta
            hub.voice._emit(relay.Voice.make_alert("AVISO", 138.0))
            with self.assertRaises(queue.Empty):
                q.get(timeout=0.15)
            c = q.get(timeout=3)  # reconectado.wav = 1,62 s
            self.assertEqual(c["zone"], "AVISO")
            self.assertEqual(c["distance_cm"], 138.0)

    def test_pare_still_interrupts_answer_immediately(self):
        with tempfile.TemporaryDirectory() as d:
            hub = self.make_hub(d)
            wav = make_wav(os.path.join(d, "answer.wav"), 3.0)
            q = hub.voice.subscribe("page-teste")
            self.add_pending(hub, "look-2", "OLHAR")
            hub.agent_say({"event_id": "look-2", "zone": "OLHAR", "text": "Vejo uma cadeira à sua frente.", "audio_path": wav})
            self.assertEqual(q.get(timeout=1)["zone"], "OLHAR")
            hub.voice._emit(relay.Voice.make_alert("PARE", 42.0))  # segurança: corta na hora
            p = q.get(timeout=0.5)
            self.assertEqual(p["zone"], "PARE")
            self.assertEqual(p["clip"], "/voice/pare.wav")
            self.assertEqual(hub.voice._active["zone"], "PARE")
            self.assertIsNone(hub.voice.pending_deferred())

    def test_answer_arriving_during_pare_is_deferred_not_lost(self):
        with tempfile.TemporaryDirectory() as d:
            hub = self.make_hub(d)
            wav = make_wav(os.path.join(d, "answer.wav"), 0.3)
            q = hub.voice.subscribe("page-teste")
            hub.voice._emit({"type": "alert", "zone": "PARE", "text": "Pare!", "clip": None})  # estimativa 1,5 s
            self.assertEqual(q.get(timeout=1)["zone"], "PARE")
            self.add_pending(hub, "voz-1", "VOZ")
            hub.agent_say({"event_id": "voz-1", "zone": "VOZ", "text": "É uma bancada.", "audio_path": wav})
            with self.assertRaises(queue.Empty):
                q.get(timeout=0.2)  # não corta o PARE
            got = q.get(timeout=3)
            self.assertEqual((got["zone"], got["text"]), ("VOZ", "É uma bancada."))

    def test_silencio_cancels_playing_answer_and_deferred(self):
        with tempfile.TemporaryDirectory() as d:
            hub = self.make_hub(d)
            wav = make_wav(os.path.join(d, "answer.wav"), 1.0)
            q = hub.voice.subscribe("page-teste")
            self.add_pending(hub, "look-3", "OLHAR")
            hub.agent_say({"event_id": "look-3", "zone": "OLHAR", "text": "Vejo um monitor.", "audio_path": wav})
            self.assertEqual(q.get(timeout=1)["zone"], "OLHAR")
            hub.voice._emit(relay.Voice.make_alert("AVISO", 140.0))  # adiado
            self.assertIsNotNone(hub.voice.pending_deferred())
            self.assertTrue(hub.run_local_command("silenciar"))
            cmd = q.get(timeout=1)
            self.assertEqual((cmd["type"], cmd["action"]), ("cmd", "stop_audio"))
            self.assertFalse(hub.voice.is_playing())
            self.assertIsNone(hub.voice.pending_deferred())
            with self.assertRaises(queue.Empty):
                q.get(timeout=1.2)  # nada do adiado toca depois


class TestAvisoAntiRepeat(unittest.TestCase):
    """AVISO de obstáculo parado não redispara o agente a cada 45 s; só volta a chamar se mudar de verdade."""

    def make_hub(self, d):
        hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False,
                        use_local_tts=False, agent_voice=True)
        calls = []

        def fake_fire(ev, snapshot=None):
            calls.append({"ev": dict(ev), "snapshot": snapshot})
            return {"ok": True, "dry_run": True}

        hub.fire = fake_fire
        return hub, calls

    def test_static_aviso_triggers_once_rearms_on_real_clear_or_change(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            hub.handle_event({"zone": "AVISO", "distance_cm": 140.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["ev"]["zone"], "AVISO")
            # depois do cooldown, mesmo obstáculo com ruído de ±5 cm → não chama o agente de novo
            hub.last_trigger["t"] -= 46
            hub._last_aviso_t -= 46
            hub.handle_event({"zone": "AVISO", "distance_cm": 144.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            # lampejo de LIVRE (bem menor que AVISO_CLEAR_SECONDS) não rearma
            hub._track_zone_telemetry({"zone": "LIVRE", "med": "-"})
            hub._track_zone_telemetry({"zone": "AVISO", "med": "141"})
            hub.last_trigger["t"] -= 46
            hub._last_aviso_t -= 46
            hub.handle_event({"zone": "AVISO", "distance_cm": 141.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            # PARE 0,1 cm (ruído) não quebra um LIVRE contínuo; LIVRE contínuo ≥ AVISO_CLEAR_SECONDS rearma
            hub._track_zone_telemetry({"zone": "LIVRE", "med": "-"})
            hub._livre_since -= (relay.AVISO_CLEAR_SECONDS + 0.5)
            hub._track_zone_telemetry({"zone": "PARE", "med": "0.1"})
            self.assertIsNotNone(hub._livre_since, "ruído PARE <3 cm não interrompe o LIVRE contínuo")
            hub._track_zone_telemetry({"zone": "LIVRE", "med": "-"})
            self.assertIsNone(hub._aviso_announced)
            # um obstáculo de verdade (AVISO) quebra o LIVRE contínuo e desarma de novo
            hub._track_zone_telemetry({"zone": "AVISO", "med": "140"})
            self.assertIsNone(hub._livre_since)
            hub.last_trigger["t"] -= 46
            hub._last_aviso_t -= 46
            hub.handle_event({"zone": "AVISO", "distance_cm": 142.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 2)
            # mesmo obstáculo de novo → não; obstáculo ≥ 20 cm mais perto → sim
            hub.last_trigger["t"] -= 46
            hub._last_aviso_t -= 46
            hub.handle_event({"zone": "AVISO", "distance_cm": 144.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 2)
            # (na prática a telemetria acompanha a aproximação; a mediana recente passa a ~118)
            for _ in range(3):
                hub._track_zone_telemetry({"zone": "AVISO", "med": "118"})
            hub.last_trigger["t"] -= 46
            hub._last_aviso_t -= 46
            hub.handle_event({"zone": "AVISO", "distance_cm": 118.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[2]["ev"]["distance_cm"], 118.0)
            # um PARE real CONFIRMADO (passou bem perto, ex.: 40 cm) rearma o AVISO; o PARE fala local e chama o
            # agente UMA vez só para contexto visual
            hub.last_trigger["t"] -= 10
            hub.handle_event({"zone": "PARE", "distance_cm": 40.0}, allow_snapshot_request=False)
            for _ in range(relay.PARE_CONFIRM_FRAMES):
                hub._track_zone_telemetry({"zone": "PARE", "med": "40"})
            self.assertEqual((len(calls), calls[3]["ev"]["zone"], calls[3]["ev"]["distance_cm"]), (4, "PARE", 40.0))
            self.assertIsNone(hub._aviso_announced)
            hub._last_aviso_t -= 46
            hub.handle_event({"zone": "AVISO", "distance_cm": 144.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 5)
            self.assertEqual(calls[4]["ev"]["zone"], "AVISO")
            hub.pending_agent.clear()

    def test_pare_noise_below_3cm_does_not_rearm_aviso(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            hub.handle_event({"zone": "AVISO", "distance_cm": 140.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            # PARE 0,1 cm é ruído: nem chama o agente nem rearma o AVISO
            hub.last_trigger["t"] -= 10
            hub.handle_event({"zone": "PARE", "distance_cm": 0.1}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            self.assertIsNotNone(hub._aviso_announced)
            hub.last_trigger["t"] -= 46
            hub.handle_event({"zone": "AVISO", "distance_cm": 141.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            hub.pending_agent.clear()

    def test_aviso_does_not_trigger_while_question_pending(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            hub.pending_agent["voz-1"] = {"ev": {"zone": "VOZ", "event_id": "voz-1"}, "zone": "VOZ", "t": time.time()}
            hub.handle_event({"zone": "AVISO", "distance_cm": 140.0}, allow_snapshot_request=False)
            self.assertEqual(calls, [], "AVISO não pode chamar o agente no meio de uma pergunta")
            self.assertIsNone(hub._aviso_announced)
            hub.pending_agent.clear()
            hub.last_trigger["t"] -= 46  # cooldown passou: agora pode
            hub.handle_event({"zone": "AVISO", "distance_cm": 140.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            hub.pending_agent.clear()

    def test_late_aviso_agent_answer_does_not_repeat_local_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            hub, _ = self.make_hub(d)
            wav = make_wav(os.path.join(d, "aviso.wav"), 0.4)
            q = hub.voice.subscribe("page-teste")
            hub.pending_agent["av-1"] = {"ev": {"zone": "AVISO", "event_id": "av-1", "distance_cm": 136.0}, "zone": "AVISO",
                                         "t": time.time()}
            hub._agent_fallback("av-1")
            first = q.get(timeout=1)
            self.assertEqual((first["zone"], first["clip"], first["fallback"]), ("AVISO", "/voice/aviso.wav", True))
            # a resposta da nuvem para o MESMO evento chega depois: não fala de novo nem corta o clipe local
            hub.agent_say({"event_id": "av-1", "zone": "AVISO", "text": "Atenção: monitor à frente.", "audio_path": wav})
            with self.assertRaises(queue.Empty):
                q.get(timeout=0.6)
            self.assertTrue(hub.voice.is_playing(), "o clipe local continua tocando até o fim")
            self.assertEqual(hub.voice._active["clip"], "/voice/aviso.wav")
            self.assertEqual(hub.voice._active["text"], first["text"])
            self.assertIsNone(hub.state.get("last_agent_audio"), "a resposta tardia não vira a última fala")

    def test_aviso_agent_answer_ignored_while_question_pending(self):
        with tempfile.TemporaryDirectory() as d:
            hub, _ = self.make_hub(d)
            wav = make_wav(os.path.join(d, "aviso.wav"), 0.4)
            q = hub.voice.subscribe("page-teste")
            hub.pending_agent["voz-2"] = {"ev": {"zone": "VOZ", "event_id": "voz-2"}, "zone": "VOZ", "t": time.time()}
            hub.agent_say({"event_id": "av-2", "zone": "AVISO", "text": "Atenção: obstáculo à frente.", "audio_path": wav})
            with self.assertRaises(queue.Empty):
                q.get(timeout=0.2)
            self.assertFalse(hub.voice.is_playing())


class TestPareLocalImmediateAndNatural(unittest.TestCase):
    """PARE/FALHA falam pelo clipe local na hora; PARE só é aceito se persistir; obstáculo parado não repete nem gasta cota."""

    def make_hub(self, d):
        hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False,
                        use_local_tts=False, agent_voice=True)
        calls = []

        def fake_fire(ev, snapshot=None):
            calls.append({"ev": dict(ev), "snapshot": snapshot})
            return {"ok": True, "dry_run": True}

        hub.fire = fake_fire
        return hub, calls

    @staticmethod
    def drain(q):
        out = []
        while True:
            try:
                out.append(q.get_nowait())
            except queue.Empty:
                return out

    def confirm_pare(self, hub, q, cm=39.0):
        hub.handle_event({"zone": "PARE", "distance_cm": cm}, allow_snapshot_request=False)
        self.assertEqual(self.drain(q), [], "PARE não pode falar antes de confirmar persistência")
        for _ in range(relay.PARE_CONFIRM_FRAMES):
            hub._track_zone_telemetry({"zone": "PARE", "med": "%.1f" % cm})
        return [a for a in self.drain(q) if a.get("type") == "alert"]

    def test_pare_confirmed_speaks_local_immediately_and_asks_agent_once(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            q = hub.voice.subscribe("page-teste")
            alerts = self.confirm_pare(hub, q, 39.0)
            self.assertEqual(len(alerts), 1)
            a = alerts[0]
            self.assertEqual((a["zone"], a["clip"]), ("PARE", "/voice/pare.wav"))
            self.assertTrue(a.get("safety"))
            self.assertIn("39 centímetros", a["text"])
            # o agente é chamado UMA vez, só para contexto visual (sem timer de fallback de 6 s)
            self.assertEqual(len(calls), 1)
            self.assertEqual((calls[0]["ev"]["zone"], calls[0]["ev"]["distance_cm"]), ("PARE", 39.0))
            self.assertIn(calls[0]["ev"]["event_id"], hub.pending_agent)

    def test_transient_pare_spike_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            q = hub.voice.subscribe("page-teste")
            old = relay.PARE_CONFIRM_WINDOW
            relay.PARE_CONFIRM_WINDOW = 0.15
            try:
                hub.handle_event({"zone": "PARE", "distance_cm": 3.7}, allow_snapshot_request=False)
                hub._track_zone_telemetry({"zone": "PARE", "med": "3.7"})   # 1 quadro só (eco da mesa)
                hub._track_zone_telemetry({"zone": "LIVRE", "med": "-"})
                time.sleep(0.3)
            finally:
                relay.PARE_CONFIRM_WINDOW = old
            self.assertEqual(self.drain(q), [], "pico isolado de 3,7 cm não pode falar")
            self.assertEqual(calls, [])
            self.assertIsNone(hub._pare_state)

    def test_static_pare_repeats_at_most_twice_then_silent_and_never_calls_cloud_again(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            q = hub.voice.subscribe("page-teste")
            alerts = self.confirm_pare(hub, q, 39.0)
            self.assertEqual(len(alerts), 1)
            self.assertEqual(len(calls), 1)
            # mesmo obstáculo logo em seguida → silêncio total
            self.assertEqual(self.confirm_pare(hub, q, 40.0), [])
            self.assertEqual(len(calls), 1)
            # passado PARE_REPEAT_SECONDS → lembrete 1/2 e depois 2/2
            for _ in range(2):
                hub._pare_state["t"] -= (relay.PARE_REPEAT_SECONDS + 0.1)
                alerts = self.confirm_pare(hub, q, 41.0)
                self.assertEqual([a["clip"] for a in alerts], ["/voice/pare.wav"])
            # terceiro lembrete não acontece: obstáculo parado não tagarela
            hub._pare_state["t"] -= (relay.PARE_REPEAT_SECONDS + 0.1)
            self.assertEqual(self.confirm_pare(hub, q, 40.0), [])
            self.assertEqual(len(calls), 1, "PARE repetido não pode chamar a nuvem de novo")
            # ficou ≥10 cm mais perto → fala na hora de novo (nuvem continua sem ser chamada)
            alerts = self.confirm_pare(hub, q, 25.0)
            self.assertEqual(len(alerts), 1)
            self.assertIn("25 centímetros", alerts[0]["text"])
            self.assertEqual(len(calls), 1)

    def test_clear_path_ends_encounter_and_new_obstacle_speaks_and_calls_agent_again(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            q = hub.voice.subscribe("page-teste")
            self.assertEqual(len(self.confirm_pare(hub, q, 39.0)), 1)
            self.assertEqual(len(calls), 1)
            hub._track_zone_telemetry({"zone": "LIVRE", "med": "-"})
            hub._pare_clear_since -= (relay.PARE_CLEAR_SECONDS + 0.5)
            hub._track_zone_telemetry({"zone": "LIVRE", "med": "-"})
            self.assertIsNone(hub._pare_state)
            alerts = self.confirm_pare(hub, q, 45.0)
            self.assertEqual(len(alerts), 1)
            self.assertEqual(len(calls), 2)

    def test_falha_speaks_local_immediately_without_cloud(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            q = hub.voice.subscribe("page-teste")
            hub.handle_event({"zone": "FALHA"}, allow_snapshot_request=False)
            a = q.get(timeout=1)
            self.assertEqual((a["zone"], a["clip"]), ("FALHA", "/voice/falha.wav"))
            self.assertTrue(a.get("safety"))
            self.assertEqual(calls, [])

    def test_agent_pare_answer_strips_repeated_pare_and_is_dropped_when_stale(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            q = hub.voice.subscribe("page-teste")
            self.confirm_pare(hub, q, 39.0)
            eid = calls[0]["ev"]["event_id"]
            alert = hub.agent_say({"event_id": eid, "zone": "PARE", "text": "Pare! Superfície branca à frente."})
            self.assertEqual(alert["text"], "Superfície branca à frente.")
            self.assertIsNone(alert["clip"])
            got = q.get(timeout=1)
            self.assertEqual((got["zone"], got["text"]), ("PARE", "Superfície branca à frente."))
            # obstáculo já saiu do PARE → complemento tardio é ignorado
            hub._pare_state = None
            hub.agent_say({"event_id": eid + "-x", "zone": "PARE", "text": "Pare! Outra coisa."})
            with self.assertRaises(queue.Empty):
                q.get(timeout=0.3)


class TestJevFastLayer(unittest.TestCase):
    """Camada rápida Jev: PARE/AVISO saem pelo Jev + TTS local (~1 s), sem chamar a LLM; falha/incerteza cai no clipe local."""

    FAKE = {"ok": True, "model": "fake/jev", "ms": 250, "cost": "0.00002", "tem_obstaculo": 0.92, "tipo": "parede",
            "tipo_conf": 0.80, "risco": "pare", "risco_conf": 0.9}

    def make_hub(self, d):
        hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False,
                        use_local_tts=False, agent_voice=True)
        calls = []

        def fake_fire(ev, snapshot=None):
            calls.append({"ev": dict(ev), "snapshot": snapshot})
            return {"ok": True, "dry_run": True}

        hub.fire = fake_fire
        return hub, calls

    def test_phrase_mapping_and_confidence_gate(self):
        r = dict(self.FAKE)
        self.assertEqual(relay.jev_phrase_for_zone("PARE", r)[0], "Parece uma parede logo à frente.")
        self.assertEqual(relay.jev_phrase_for_zone("AVISO", dict(r, tipo="movel"))[0], "Atenção: parece um móvel à frente.")
        self.assertIsNone(relay.jev_phrase_for_zone("PARE", dict(r, tem_obstaculo=0.2))[0])
        self.assertIsNone(relay.jev_phrase_for_zone("PARE", dict(r, tipo="vazio"))[0])
        self.assertIsNone(relay.jev_phrase_for_zone("PARE", dict(r, tipo_conf=0.2))[0])

    def test_pare_with_jev_skips_cloud_and_speaks_short_complement(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            hub.jev = types.SimpleNamespace(model="fake/jev")
            q = hub.voice.subscribe("page-teste")
            old = relay.classify_glasses
            relay.classify_glasses = lambda client, state, path: dict(self.FAKE)
            try:
                hub.handle_event({"zone": "PARE", "distance_cm": 39.0}, allow_snapshot_request=False)
                for _ in range(relay.PARE_CONFIRM_FRAMES):
                    hub._track_zone_telemetry({"zone": "PARE", "med": "39"})
                first = q.get(timeout=1)
                self.assertEqual((first["zone"], first["clip"]), ("PARE", "/voice/pare.wav"))
                self.assertEqual(calls, [], "com Jev, PARE não chama a nuvem")
                self.assertNotIn("PARE", [v.get("zone") for v in hub.pending_agent.values()])
                hub._jev_decide({"zone": "PARE", "distance_cm": 39.0, "event_id": "jev-teste"}, "/tmp/inexistente.jpg")
                # enquanto o clipe de PARE toca (prioridade 3), o complemento "VOZ" (prioridade 2) espera a vez
                d = hub.voice.pending_deferred()
                self.assertIsNotNone(d)
                self.assertEqual((d["alert"]["zone"], d["alert"]["text"]), ("VOZ", "Parece uma parede logo à frente."))
                cur = hub.voice._active
                cur["until"] = time.time() - 0.01
                hub.voice._finish(cur["token"])
                comp = q.get(timeout=1)
                self.assertEqual((comp["zone"], comp["text"], comp["jev"]), ("VOZ", "Parece uma parede logo à frente.", True))
            finally:
                relay.classify_glasses = old

    def test_aviso_with_jev_uses_fast_layer_not_cloud(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            hub.jev = types.SimpleNamespace(model="fake/jev")
            with open(os.path.join(d, "latest.jpg"), "wb") as f:
                f.write(b"\xff\xd8fake")
            q = hub.voice.subscribe("page-teste")
            old = relay.classify_glasses
            relay.classify_glasses = lambda client, state, path: dict(self.FAKE)
            try:
                hub.handle_event({"zone": "AVISO", "distance_cm": 135.0}, allow_snapshot_request=False)
                a = q.get(timeout=2)
                self.assertEqual((a["zone"], a["text"]), ("AVISO", "Atenção: parece uma parede à frente, a mais ou menos 1 metro e 35 centímetros."))
                self.assertTrue(a.get("jev"))
                self.assertEqual(calls, [], "com Jev, AVISO não chama a nuvem")
            finally:
                relay.classify_glasses = old

    def test_jev_error_on_aviso_falls_back_to_local_clip(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            hub.jev = types.SimpleNamespace(model="fake/jev")
            with open(os.path.join(d, "latest.jpg"), "wb") as f:
                f.write(b"\xff\xd8fake")
            q = hub.voice.subscribe("page-teste")
            old = relay.classify_glasses

            def boom(*a, **k):
                raise RuntimeError("gateway fora")

            relay.classify_glasses = boom
            try:
                hub.handle_event({"zone": "AVISO", "distance_cm": 135.0}, allow_snapshot_request=False)
                a = q.get(timeout=2)
                self.assertEqual((a["zone"], a["clip"], bool(a.get("fallback"))), ("AVISO", "/voice/aviso.wav", True))
                self.assertEqual(calls, [])
            finally:
                relay.classify_glasses = old


class TestDistanceSanitized(unittest.TestCase):
    """A distância do ultrassom é considerada com cuidado: só leitura válida (3–400 cm) em PARE/AVISO entra em fala, OLHAR/VOZ e Jev."""

    def make_hub(self, d):
        hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False,
                        use_local_tts=False, agent_voice=True)
        return hub

    def _say(self, hub, q, intent):
        hub.run_local_command(intent)
        return q.get(timeout=1)["text"]

    def test_voice_distance_command_handles_noise_and_missing_readings(self):
        with tempfile.TemporaryDirectory() as d:
            hub = self.make_hub(d)
            q = hub.voice.subscribe("page-teste")

            def ask(zone, med):
                with hub.lock:
                    hub.state["last_telemetry"] = {"zone": zone, "med": med}
                return self._say(hub, q, "distancia")

            # ruído de 0,1 cm em PARE não pode virar "nada ao alcance" nem "0 centímetros"
            t = relay.normalize_voice_text(ask("PARE", "0.1"))
            self.assertIn("cuidado", t)
            self.assertIn("sem leitura exata", t)
            self.assertNotIn("nada ao alcance", t)
            # leitura real em PARE fala a distância
            self.assertIn("42 centimetros", relay.normalize_voice_text(ask("PARE", "42.5")))
            # AVISO sem número não vira "caminho livre"
            t = relay.normalize_voice_text(ask("AVISO", "-"))
            self.assertIn("obstaculo a frente", t)
            self.assertIn("sem leitura exata", t)
            self.assertNotIn("livre", t)
            # AVISO com número fala a distância arredondada
            self.assertIn("1 metro e 32 centimetros", relay.normalize_voice_text(ask("AVISO", "132.4")))
            # LIVRE com eco distante continua dizendo caminho livre + distância; sem eco, nada ao alcance
            t = relay.normalize_voice_text(ask("LIVRE", "230.0"))
            self.assertIn("2 metros e 30 centimetros", t)
            self.assertIn("livre", t)
            self.assertIn("nada ao alcance", relay.normalize_voice_text(ask("LIVRE", "-")))
            self.assertIn("sem leitura agora", relay.normalize_voice_text(ask("FALHA", "-")))

    def test_look_and_voice_ask_only_accept_valid_sonar_distance(self):
        with tempfile.TemporaryDirectory() as d:
            hub = self.make_hub(d)
            hub.serial = FakeSerial()
            calls = []
            hub.fire = lambda ev, snapshot=None: calls.append(dict(ev)) or {"ok": True, "dry_run": True}
            # OLHAR: ruído 0,1 cm em PARE → None; AVISO 132,4 → 132,4; LIVRE com eco 42 → None
            with hub.lock:
                hub.state["last_telemetry"] = {"zone": "PARE", "med": "0.1"}
            res = hub.look_now()
            self.assertIsNone(res["distance_cm"])
            hub.pending = None
            hub.pending_agent.clear()
            with hub.lock:
                hub.state["last_telemetry"] = {"zone": "AVISO", "med": "132.4"}
            res = hub.look_now()
            self.assertEqual(res["distance_cm"], 132.4)
            hub.pending = None
            hub.pending_agent.clear()
            # VOZ: mesma regra no evento enviado ao agente
            with hub.lock:
                hub.state["last_telemetry"] = {"zone": "PARE", "med": "0.2"}
            hub.voice_ask("tem algo na minha frente?")
            self.assertIsNone(hub.pending["distance_cm"])
            hub.pending = None
            hub.pending_agent.clear()
            with hub.lock:
                hub.state["last_telemetry"] = {"zone": "AVISO", "med": "141.7"}
            hub.voice_ask("tem algo na minha frente?")
            self.assertEqual(hub.pending["distance_cm"], 141.7)
            hub.pending = None
            hub.pending_agent.clear()

    def test_jev_aviso_phrase_carries_sonar_distance(self):
        r = {"ok": True, "tem_obstaculo": 0.92, "tipo": "parede", "tipo_conf": 0.80, "risco": "aviso"}
        phrase, why = relay.jev_phrase_for_zone("AVISO", r, 135.0)
        self.assertEqual(phrase, "Atenção: parece uma parede à frente, a mais ou menos 1 metro e 35 centímetros.")
        # PARE: o clipe local já disse a distância; complemento não repete
        p2, _ = relay.jev_phrase_for_zone("PARE", r, 39.0)
        self.assertEqual(p2, "Parece uma parede logo à frente.")
        # distância inválida/ausente não entra na frase
        p3, _ = relay.jev_phrase_for_zone("AVISO", r, 0.2)
        self.assertEqual(p3, "Atenção: parece uma parede à frente.")


class TestModesAndStableDistance(unittest.TestCase):
    """Modos parado/andando, PARE com eco instável (≥20 cm confirma rápido) e distância suavizada."""

    def make_hub(self, d, **kw):
        hub = relay.Hub(d, trigger=False, mac_voice=False, rotate=0, enhance=False, use_parakeet=False,
                        use_local_tts=False, agent_voice=True, **kw)
        calls = []

        def fake_fire(ev, snapshot=None):
            calls.append({"ev": dict(ev), "snapshot": snapshot})
            return {"ok": True, "dry_run": True}

        hub.fire = fake_fire
        return hub, calls

    @staticmethod
    def drain(q):
        out = []
        while True:
            try:
                out.append(q.get_nowait())
            except queue.Empty:
                return out

    @staticmethod
    def wait_alert(q, timeout=1.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            m = q.get(timeout=max(0.05, deadline - time.time()))
            if m.get("type") == "alert":
                return m
        raise AssertionError("nenhum alerta recebido")

    def test_mode_commands(self):
        cases = {"Modo parado": "modo_parado", "Estou sentado trabalhando": "modo_parado", "Pausar os avisos": "modo_parado",
                 "Modo andando": "modo_andando", "Vamos andar": "modo_andando", "Estou caminhando": "modo_andando",
                 "Olhar agora": "olhar", "O que tem na minha frente?": "olhar"}
        for text, expected in cases.items():
            self.assertEqual(relay.match_voice_command(text), expected, text)

    def test_parado_mode_silences_sonar_but_keeps_look_and_voice(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            q = hub.voice.subscribe("page-teste")
            hub.serial = FakeSerial()
            # comando falado troca o modo e confirma
            self.assertTrue(hub.run_local_command("modo_parado"))
            a = self.wait_alert(q)
            self.assertEqual((a["zone"], a["intent"]), ("VOZ", "modo_parado"))
            self.assertEqual(hub.mode, "parado")
            self.assertIn("modo parado", relay.normalize_voice_text(a["text"]))
            self.assertEqual(hub.state["mode"], "parado")
            # PARE e AVISO do sonar não falam nem chamam ninguém em modo parado
            hub.handle_event({"zone": "PARE", "distance_cm": 42.0}, allow_snapshot_request=False)
            for _ in range(4):
                hub._track_zone_telemetry({"zone": "PARE", "med": "42"})
            hub.handle_event({"zone": "AVISO", "distance_cm": 130.0}, allow_snapshot_request=False)
            hub.handle_event({"zone": "FALHA"}, allow_snapshot_request=False)
            time.sleep(0.6)
            self.assertEqual([m for m in self.drain(q) if m.get("type") == "alert"], [])
            self.assertEqual(calls, [])
            # OLHAR continua funcional: pede foto e manda para o agente descrever o ambiente
            self.assertTrue(hub.run_local_command("olhar"))
            msgs = [m for m in self.drain(q) if m.get("type") == "alert"]
            self.assertEqual(msgs[0]["text"], "Olhando agora.")
            self.assertEqual(hub.pending.get("zone"), "OLHAR")
            self.assertEqual(hub.serial.written[-1], b"c")
            hub.pending = None
            hub.pending_agent.clear()
            # volta para andando: AVISO seguinte volta a chamar o agente e PARE fala local
            self.assertTrue(hub.run_local_command("modo_andando"))
            q_all = [m for m in self.drain(q) if m.get("type") == "alert"]
            self.assertEqual(q_all[-1]["intent"], "modo_andando")
            hub.handle_event({"zone": "AVISO", "distance_cm": 130.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["ev"]["zone"], "AVISO")

    def test_unstable_echo_far_pare_confirms_fast_but_near_noise_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            q = hub.voice.subscribe("page-teste")
            old = relay.PARE_CONFIRM_WINDOW
            relay.PARE_CONFIRM_WINDOW = 0.25
            try:
                # obstáculo real a ~50 cm com eco instável: EVENT + 1 quadro TEL já confirma
                hub.handle_event({"zone": "PARE", "distance_cm": 50.8}, allow_snapshot_request=False)
                hub._track_zone_telemetry({"zone": "PARE", "med": "50.2"})
                a = q.get(timeout=1)
                self.assertEqual((a["zone"], a["clip"]), ("PARE", "/voice/pare.wav"))
                self.assertIn("50 centímetros", a["text"])
                self.assertEqual(len(calls), 1)
                # pico de mesa 4,6 cm com 1–2 quadros continua ignorado
                hub._pare_state = None
                hub.pending_agent.clear()
                self.drain(q)
                hub.handle_event({"zone": "PARE", "distance_cm": 4.6}, allow_snapshot_request=False)
                hub._track_zone_telemetry({"zone": "PARE", "med": "4.6"})
                hub._track_zone_telemetry({"zone": "PARE", "med": "4.8"})
                time.sleep(0.45)
                self.assertEqual([m for m in self.drain(q) if m.get("type") == "alert"], [])
                self.assertEqual(len(calls), 1)
            finally:
                relay.PARE_CONFIRM_WINDOW = old

    def test_aviso_distance_smoothed_and_rounded_to_5cm(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            for med in ("143.0", "147.0", "141.0", "145.0"):
                hub._track_zone_telemetry({"zone": "AVISO", "med": med})
            hub.handle_event({"zone": "AVISO", "distance_cm": 118.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["ev"]["distance_cm"], 143.0)  # mediana de [143,147,141,145,118] = 143 (o pico 118 não domina)
            r = {"ok": True, "tem_obstaculo": 0.9, "tipo": "parede", "tipo_conf": 0.8, "risco": "aviso"}
            phrase, _ = relay.jev_phrase_for_zone("AVISO", r, 147.0)
            self.assertEqual(phrase, "Atenção: parece uma parede à frente, a mais ou menos 1 metro e 45 centímetros.")
            phrase, _ = relay.jev_phrase_for_zone("AVISO", r, 104.0)
            self.assertEqual(phrase, "Atenção: parece uma parede à frente, a mais ou menos 1 metro e 5 centímetros.")

    def test_aviso_chatter_min_gap(self):
        with tempfile.TemporaryDirectory() as d:
            hub, calls = self.make_hub(d)
            hub.handle_event({"zone": "AVISO", "distance_cm": 140.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            # eco oscilou e mudou ≥20 cm logo em seguida (2 s): não tagarela
            hub._last_aviso_t = time.time() - 2.0
            hub.last_trigger["t"] -= 46
            hub.handle_event({"zone": "AVISO", "distance_cm": 100.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 1)
            # passado AVISO_MIN_GAP, volta a anunciar
            hub._last_aviso_t = time.time() - (relay.AVISO_MIN_GAP + 0.5)
            hub.last_trigger["t"] -= 46
            hub.handle_event({"zone": "AVISO", "distance_cm": 100.0}, allow_snapshot_request=False)
            self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
