#!/usr/bin/env python3
"""Camada rápida de decisão dos Óculos IA: Jev (TypeSafe System One) via Vercel AI Gateway.

O Jev é um modelo de decisão estruturada (não gera texto livre): recebe um estado (texto + foto) e
perguntas tipadas, e devolve escolhas, notas e probabilidades. Em ~1 s ele classifica o que há à
frente ("parede", "móvel", "pessoa", "degrau/buraco", "objeto", "veículo") e o risco; o hub fala
a frase curta pelo TTS local. A LLM (agente) continua responsável por descrição completa,
conversa e perguntas abertas (OLHAR/VOZ).

Endpoint (OpenAI-compatible Decisions API do AI Gateway):
    POST https://ai-gateway.vercel.sh/v1/decisions
    Authorization: Bearer <AI Gateway API key>
    {"model": "typesafe-ai/jev-1.16.0", "input": [...], "questions": [...]}

A chave NUNCA entra no código: vem de AI_GATEWAY_API_KEY ou do arquivo indicado em
OCULOS_JEV_KEY_FILE (ou VERCEL_AI_GATEWAY_KEY_FILE). Só stdlib.
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request

DECISIONS_URL = os.environ.get("OCULOS_JEV_URL") or "https://ai-gateway.vercel.sh/v1/decisions"
DEFAULT_MODEL = os.environ.get("OCULOS_JEV_MODEL") or "typesafe-ai/jev-1.16.0"  # 1.16.0 aceita imagem
# Ordem de precedência: variáveis específicas do projeto primeiro; depois o arquivo indicado; por último
# a variável padrão AI_GATEWAY_API_KEY (pode estar definida no shell para outros agentes).
KEY_ENVS = ("OCULOS_JEV_KEY",)
KEY_FILE_ENVS = ("OCULOS_JEV_KEY_FILE", "VERCEL_AI_GATEWAY_KEY_FILE")
FALLBACK_KEY_ENVS = ("AI_GATEWAY_API_KEY",)

# Perguntas fixas para a cena dos óculos (podem ir todas na mesma chamada; o Jev responde em paralelo).
GLASSES_QUESTIONS = [
    {"type": "predicate", "name": "tem_obstaculo",
     "instructions": "Há um obstáculo físico real diretamente à frente do usuário nesta foto (parede, porta, móvel, pessoa, animal, degrau, buraco, veículo ou objeto no caminho), e não apenas chão, teto, parede de fundo distante ou sombra?"},
    {"type": "choice", "name": "tipo",
     "instructions": "Qual é o tipo do principal obstáculo diretamente à frente do usuário?",
     "choices": [
         {"value": "parede", "description": "parede, porta, portão ou superfície plana vertical"},
         {"value": "movel", "description": "cadeira, mesa, cama, sofá, armário ou outro móvel"},
         {"value": "pessoa", "description": "pessoa ou animal"},
         {"value": "degrau_buraco", "description": "degrau, escada, buraco ou desnível no chão"},
         {"value": "objeto", "description": "caixa, sacola, cabo, lixeira, vaso ou objeto pequeno no caminho"},
         {"value": "veiculo", "description": "carro, moto, bicicleta ou porta de veículo"},
         {"value": "vazio", "description": "nada identificável à frente / caminho livre"},
     ]},
    {"type": "choice", "name": "risco",
     "instructions": "Considerando a foto e a distância medida pelo sensor ultrassônico, qual cuidado é indicado?",
     "choices": [
         {"value": "pare", "description": "pare imediatamente: obstáculo a menos de 60 cm"},
         {"value": "aviso", "description": "atenção: obstáculo entre 60 cm e 1,5 m"},
         {"value": "livre", "description": "caminho livre: nada próximo"},
     ]},
]

# Frases curtas faladas pelo TTS local (sem nuvem de linguagem). Chave = zona + tipo do Jev.
# Linguagem deliberadamente probabilística ("parece") porque o Jev é um classificador rápido e pode errar o tipo.
PHRASES = {
    "PARE": {
        "parede": "Parece uma parede logo à frente.",
        "movel": "Parece um móvel logo à frente.",
        "pessoa": "Parece uma pessoa logo à frente.",
        "degrau_buraco": "Cuidado: parece um degrau ou buraco logo à frente.",
        "objeto": "Parece um objeto no caminho.",
        "veiculo": "Parece um veículo à frente.",
    },
    "AVISO": {
        "parede": "Atenção: parece uma parede à frente",
        "movel": "Atenção: parece um móvel à frente",
        "pessoa": "Atenção: parece uma pessoa à frente",
        "degrau_buraco": "Atenção: parece haver um degrau ou buraco à frente",
        "objeto": "Atenção: parece um objeto no caminho",
        "veiculo": "Atenção: parece um veículo à frente",
    },
}


class JevError(RuntimeError):
    pass


def load_api_key():
    """Lê a chave do gateway: variáveis de ambiente primeiro, depois arquivos privados indicados."""
    for name in KEY_ENVS:
        v = (os.environ.get(name) or "").strip()
        if v:
            return v
    for name in KEY_FILE_ENVS:
        p = (os.environ.get(name) or "").strip()
        if p and os.path.exists(p):
            try:
                with open(p) as f:
                    v = f.read().strip()
                if v:
                    return v
            except OSError:
                pass
    for name in FALLBACK_KEY_ENVS:
        v = (os.environ.get(name) or "").strip()
        if v:
            return v
    return ""


class JevClient:
    """Cliente mínimo para POST /v1/decisions (stdlib, sem SDK)."""

    def __init__(self, api_key=None, model=None, url=None, timeout=8.0):
        self.api_key = (api_key if api_key is not None else load_api_key()).strip()
        self.model = model or DEFAULT_MODEL
        self.url = url or DECISIONS_URL
        self.timeout = float(timeout)
        self.last_ms = None
        self.last_cost = None

    @classmethod
    def from_env(cls, timeout=8.0):
        key = load_api_key()
        if not key:
            return None
        return cls(api_key=key, timeout=timeout)

    def available(self):
        return bool(self.api_key and self.url and self.model)

    def decide(self, state, questions, image_path=None, detail="low", timeout=None):
        """Envia estado (texto e, opcionalmente, JPEG) + perguntas tipadas. Devolve dict normalizado:
        {"answers": {nome: {...}}, "model", "ms", "usage", "cost"}."""
        if not self.available():
            raise JevError("Jev não configurado (sem chave do AI Gateway)")
        content = [{"type": "input_text", "text": state}]
        if image_path:
            try:
                with open(image_path, "rb") as f:
                    data = f.read()
            except OSError as e:
                raise JevError("não consegui ler a imagem: %r" % (e,))
            if data[:2] != b"\xff\xd8":
                raise JevError("imagem não é JPEG")
            b64 = base64.b64encode(data).decode("ascii")
            content.append({"type": "input_image", "image_url": "data:image/jpeg;base64," + b64, "detail": detail})
            inp = [{"role": "user", "content": content}]
        else:
            inp = state
        payload = {"model": self.model, "input": inp, "questions": questions}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, method="POST",
                                     headers={"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                raw = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                msg = e.read().decode("utf-8", "replace")[:300]
            except Exception:  # noqa: BLE001
                msg = ""
            raise JevError("HTTP %d: %s" % (e.code, msg or e.reason))
        except Exception as e:  # noqa: BLE001
            raise JevError("falha de rede: %r" % (e,))
        self.last_ms = int((time.time() - t0) * 1000)
        meta = (raw.get("provider_metadata") or {}).get("gateway") or {}
        self.last_cost = meta.get("cost")
        answers = {}
        for a in raw.get("answers") or []:
            if isinstance(a, dict) and a.get("name"):
                answers[a["name"]] = a
        return {"answers": answers, "model": raw.get("model") or self.model, "ms": self.last_ms,
                "usage": raw.get("usage"), "cost": self.last_cost, "raw": raw}


def classify_glasses(client, state_text, image_path, questions=None, timeout=None):
    """Classifica a cena dos óculos com o Jev. Devolve dict simples pronto para o hub."""
    res = client.decide(state_text, questions or GLASSES_QUESTIONS, image_path=image_path, timeout=timeout)
    ans = res["answers"]
    obst = ans.get("tem_obstaculo") or {}
    tipo = ans.get("tipo") or {}
    risco = ans.get("risco") or {}
    probs = {p.get("value"): p.get("probability") for p in (tipo.get("probabilities") or []) if isinstance(p, dict)}
    return {
        "ok": True,
        "model": res.get("model"),
        "ms": res.get("ms"),
        "cost": res.get("cost"),
        "usage": res.get("usage"),
        "tem_obstaculo": float(obst.get("probability") or 0.0),
        "tipo": tipo.get("choice") or "",
        "tipo_conf": float(tipo.get("confidence") or 0.0),
        "tipo_probs": probs,
        "risco": risco.get("choice") or "",
        "risco_conf": float(risco.get("confidence") or 0.0),
    }


def state_text(zone, distance_cm=None, extra=""):
    """Texto de estado que acompanha a foto enviada ao Jev."""
    if distance_cm is None:
        d = "sem leitura de distância"
    else:
        d = "a aproximadamente %.0f centímetros" % distance_cm
    base = ("Foto tirada pela câmera dos óculos, apontada para a frente de uma pessoa cega. "
            "O sensor ultrassônico frontal indica obstáculo na zona %s, %s." % (zone, d))
    return (base + (" " + extra).strip()) if extra else base


def dist_ptbr(cm):
    """135 -> '1 metro e 35 centímetros'; 42 -> '42 centímetros'."""
    try:
        cm = float(cm)
    except (TypeError, ValueError):
        return None
    if cm != cm or cm < 5.0 or cm > 400.0:
        return None
    total = int(round(cm))
    if total < 100:
        return "%d centímetros" % total
    m, c = divmod(total, 100)
    return "%d metro%s" % (m, "s" if m > 1 else "") + ("" if c == 0 else " e %d centímetros" % c)


def phrase_for_zone(zone, result, distance_cm=None, min_obstacle=0.55, min_type_conf=0.40):
    """Escolhe a frase curta para a zona, ou None se a classificação for incerta/vazia.
    Devolve (frase, motivo) — frase None significa: não complementar (PARE) ou usar clipe genérico (AVISO).
    No AVISO (que é o aviso principal quando o Jev está ativo), a distância do sonar entra na frase;
    no PARE o clipe local imediato já disse a distância, então o complemento não a repete."""
    if not result or not result.get("ok"):
        return None, "sem resultado"
    tipo = result.get("tipo") or ""
    if result.get("tem_obstaculo", 0.0) < min_obstacle:
        return None, "sem obstáculo claro (prob %.2f)" % result.get("tem_obstaculo", 0.0)
    if tipo in ("", "vazio") or tipo not in PHRASES.get(zone, {}):
        return None, "tipo incerto (%r)" % tipo
    if result.get("tipo_conf", 0.0) < min_type_conf:
        return None, "baixa confiança no tipo %s (%.2f)" % (tipo, result.get("tipo_conf", 0.0))
    phrase = PHRASES[zone][tipo]
    d_used = None
    if zone == "AVISO":
        # AVISO é o aviso principal quando o Jev está ativo: inclui a distância do sonar, arredondada a 5 cm
        # (o HC-SR04 erra alguns cm; precisão de centímetro inteiro seria falsa).
        raw = dist_ptbr(distance_cm)
        if raw:
            d_used = dist_ptbr(int(round(float(distance_cm) / 5.0)) * 5)
            phrase = phrase + ", a mais ou menos %s." % d_used
        else:
            phrase = phrase + "."
    else:
        phrase = phrase + "." if not phrase.endswith(".") else phrase
    return phrase, "tipo=%s conf=%.2f%s" % (tipo, result.get("tipo_conf", 0.0), (" dist=%s" % d_used) if d_used else "")
