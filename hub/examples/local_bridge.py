#!/usr/bin/env python3
"""Agente de exemplo (mínimo) para a ponte do hub Óculos IA — só biblioteca padrão.

Não tem visão nem LLM: serve para exercitar o contrato de ponta a ponta sem depender de nuvem.
Para cada evento que o hub envia, responde com uma frase curta via POST /say no hub.

Uso (troque <HUB> pelo endereço do computador que roda o hub; veja docs/voz-e-agente.md):
  python3 examples/local_bridge.py --port 9017 --hub http://<HUB>:8787

E no hub (outro terminal):
  OCULOS_BRIDGE_URL=http://<HUB>:9017 OCULOS_BRIDGE_AGENT_ID=demo OCULOS_BRIDGE_ROUTINE_ID=eco \
    python3 relay.py --no-serial --no-voice-always --http-port 8787 --out-dir /tmp/oculos-demo

  # dispara um evento sintético (sem placa) — o hub chama a ponte, a ponte responde no /say
  curl -s -X POST http://<HUB>:8787/event -H 'Content-Type: application/json' \
       -d '{"zone":"AVISO","distance_cm":95}'

Troque este arquivo pelo seu agente de verdade (LLM com visão, regras, n8n, etc.): o contrato é
POST /v1/agents/<agent>/routines/<routine>/run com {"payload": "<json>"} e, depois, POST /say.
"""
import argparse
import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def dist_ptbr(cm):
    try:
        cm = float(cm)
    except (TypeError, ValueError):
        return None
    if cm < 5:
        return None
    total = int(round(cm))
    if total < 100:
        return "%d centímetros" % total
    m, c = divmod(total, 100)
    return "%d metro%s" % (m, "s" if m > 1 else "") + ("" if c == 0 else " e %d centímetros" % c)


def reply_text(ev):
    """Resposta boba de exemplo por zona — aqui é onde entra o seu LLM/visão."""
    zone = ev.get("zone")
    d = dist_ptbr(ev.get("distance_cm"))
    if zone == "PARE":
        return ("Pare! Obstáculo a %s." % d) if d else "Pare! Obstáculo muito perto."
    if zone == "FALHA":
        return "Atenção! Sensor sem leitura. Cuidado."
    if zone == "AVISO":
        return ("Atenção: obstáculo à frente, a %s." % d) if d else "Atenção: obstáculo à frente."
    if zone == "OLHAR":
        snap = os.path.basename(ev.get("snapshot") or "") or "sem foto"
        return "Recebi a foto (%s). Este agente de exemplo não tem visão; troque a ponte por um modelo com imagem." % snap
    if zone == "VOZ":
        return "Você disse: %s. Este é o agente de exemplo." % (ev.get("user_text") or "").strip()
    return "Evento recebido: %s." % zone


def post_say(hub_url, ev, log):
    text = reply_text(ev)
    body = json.dumps({"event_id": ev.get("event_id"), "zone": ev.get("zone"), "text": text}).encode()
    req = urllib.request.Request(hub_url.rstrip("/") + "/say", data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            log("POST /say -> %s %s" % (r.status, r.read().decode("utf-8", "replace")[:160]))
    except Exception as e:  # noqa: BLE001
        log("erro no POST /say: %r" % (e,))


def make_handler(hub_url, delay, log):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(n) if n else b""
            if not (self.path.startswith("/v1/agents/") and "/routines/" in self.path and self.path.endswith("/run")):
                self._send(404, {"error": "rota desconhecida"})
                return
            try:
                outer = json.loads(raw.decode("utf-8"))
                ev = json.loads(outer.get("payload") or "{}")
            except (ValueError, AttributeError):
                self._send(400, {"error": "payload inválido"})
                return
            log("evento recebido: zone=%s event_id=%s distance_cm=%s snapshot=%s" % (
                ev.get("zone"), ev.get("event_id"), ev.get("distance_cm"), ev.get("snapshot")))
            self._send(202, {"runId": "exemplo-%d" % int(time.time() * 1000), "deliveryId": "demo"})
            threading.Timer(delay, post_say, args=(hub_url, ev, log)).start()

    return H


def main():
    ap = argparse.ArgumentParser(description="Agente de exemplo para a ponte do hub Óculos IA")
    ap.add_argument("--port", type=int, default=9017)
    ap.add_argument("--hub", default=os.environ.get("OCULOS_HUB_URL", ""), help="URL do hub onde fica o POST /say (ex.: http://<HUB>:8787) ou defina OCULOS_HUB_URL")
    ap.add_argument("--delay", type=float, default=0.3, help="segundos antes de responder (simula 'pensar')")
    a = ap.parse_args()
    if not a.hub:
        ap.error("informe --hub com o endereço do hub (ou defina OCULOS_HUB_URL), ex.: --hub http://<HUB>:8787")

    def log(msg):
        print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)

    srv = ThreadingHTTPServer(("", a.port), make_handler(a.hub, a.delay, log))
    log("ponte de exemplo ouvindo na porta %d (hub=%s)" % (a.port, a.hub))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
