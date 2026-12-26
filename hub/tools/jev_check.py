#!/usr/bin/env python3
"""Testa a camada rápida Jev numa foto (JPEG) qualquer — sem placa, sem hub.

Uso:
  OCULOS_JEV_KEY_FILE=/caminho/da/chave python3 tools/jev_check.py foto.jpg --zone PARE --dist 40
  # ou defina AI_GATEWAY_API_KEY no ambiente

Saída: JSON com a classificação (tipo, confiança, risco, latência, custo) e a frase que o hub falaria.
A chave é lida de OCULOS_JEV_KEY, OCULOS_JEV_KEY_FILE, VERCEL_AI_GATEWAY_KEY_FILE ou AI_GATEWAY_API_KEY.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import jev_client  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="Classifica uma foto com o Jev (TypeSafe System One via Vercel AI Gateway)")
    ap.add_argument("image", help="caminho de um JPEG")
    ap.add_argument("--zone", default="AVISO", choices=["PARE", "AVISO"])
    ap.add_argument("--dist", type=float, default=None, help="distância do sonar em cm (opcional)")
    ap.add_argument("--model", default=None, help="modelo do gateway (padrão: typesafe-ai/jev-1.16.0, com visão)")
    ap.add_argument("--timeout", type=float, default=15.0)
    a = ap.parse_args()
    key = jev_client.load_api_key()
    if not key:
        print("Jev não configurado: defina OCULOS_JEV_KEY_FILE (arquivo com a chave) ou AI_GATEWAY_API_KEY", file=sys.stderr)
        return 2
    client = jev_client.JevClient(api_key=key, model=a.model, timeout=a.timeout)
    try:
        res = jev_client.classify_glasses(client, jev_client.state_text(a.zone, a.dist), a.image)
    except jev_client.JevError as e:
        print("erro no Jev: %s" % e, file=sys.stderr)
        return 1
    phrase, why = jev_client.phrase_for_zone(a.zone, res)
    out = {k: res.get(k) for k in ("ok", "model", "ms", "cost", "tem_obstaculo", "tipo", "tipo_conf", "risco", "risco_conf")}
    out["frase"] = phrase
    out["motivo"] = why
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
