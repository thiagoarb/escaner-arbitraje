import json
import os
from datetime import datetime, timezone, timedelta
import urllib.request
import urllib.parse

API_KEY = os.environ.get("ODDS_API_KEY", "").strip()
REGIONS = "eu,uk"
MARKETS = "h2h"
ODDS_FORMAT = "decimal"

# Filtro de tiempo (en UTC):
# Solo partidos que empiecen desde (ahora - MINUTOS_TOLERANCIA_INICIO)
# hasta (ahora + MAX_HORAS_ADELANTE)
MINUTOS_TOLERANCIA_INICIO = 0
MAX_HORAS_ADELANTE = 6

# Filtros de realismo:
CASAS_PERMITIDAS = []
GANANCIA_MIN_PCT = 0.2
GANANCIA_MAX_PCT = 8.0


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        remaining = resp.headers.get("x-requests-remaining")
        used = resp.headers.get("x-requests-used")
        data = json.loads(resp.read().decode("utf-8"))
        return data, remaining, used


def parsear_hora_iso(valor_iso):
    if not valor_iso:
        return None
    try:
        # Maneja sufijo "Z" o desplazamiento "+00:00"
        normalizado = valor_iso.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalizado)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def partido_en_ventana_proxima(evento, ahora_utc):
    inicio_dt = parsear_hora_iso(evento.get("commence_time"))
    if not inicio_dt:
        return False

    limite_inferior = ahora_utc - timedelta(minutes=MINUTOS_TOLERANCIA_INICIO)
    limite_superior = ahora_utc + timedelta(hours=MAX_HORAS_ADELANTE)

    return limite_inferior <= inicio_dt <= limite_superior


def casa_habilitada(nombre_casa):
    if not CASAS_PERMITIDAS:
        return True
    nombre_limpio = nombre_casa.strip().lower()
    return any(permitida.strip().lower() in nombre_limpio for permitida in CASAS_PERMITIDAS)


def calcular_arbitraje_evento(evento):
    bookmakers = evento.get("bookmakers") or []
    if not bookmakers:
        return None

    mejores = {}
    casas_usadas = set()

    for casa in bookmakers:
        nombre_casa = casa.get("title") or casa.get("key") or ""
        if not nombre_casa or not casa_habilitada(nombre_casa):
            continue

        for mercado in (casa.get("markets") or []):
            if mercado.get("key") != "h2h":
                continue
            for opcion in (mercado.get("outcomes") or []):
                nombre_op = opcion.get("name")
                cuota = opcion.get("price")
                if not nombre_op or not isinstance(cuota, (int, float)) or cuota <= 1.01:
                    continue

                if nombre_op not in mejores or cuota > mejores[nombre_op]["cuota"]:
                    mejores[nombre_op] = {
                        "resultado": nombre_op,
                        "casa": nombre_casa,
                        "cuota": float(cuota),
                    }
                    casas_usadas.add(nombre_casa)

    if len(mejores) < 2 or len(casas_usadas) < 2:
        return None

    suma_inversa = sum(1.0 / item["cuota"] for item in mejores.values())
    if suma_inversa >= 1.0:
        return None

    ganancia_pct = ((1.0 / suma_inversa) - 1.0) * 100.0
    if ganancia_pct < GANANCIA_MIN_PCT or ganancia_pct > GANANCIA_MAX_PCT:
        return None

    apuestas = []
    for item in mejores.values():
        proporcion_stake = ((1.0 / item["cuota"]) / suma_inversa) * 100.0
        apuestas.append({
            "resultado": item["resultado"],
            "casa": item["casa"],
            "cuota": round(item["cuota"], 3),
            "porcentaje_stake": round(proporcion_stake, 2),
        })

    return {
        "deporte": evento.get("sport_title") or evento.get("sport_key") or "Deporte",
        "partido": f"{evento.get('home_team', 'Local')} vs {evento.get('away_team', 'Visitante')}",
        "inicio": evento.get("commence_time", ""),
        "ganancia_pct": round(ganancia_pct, 2),
        "apuestas": apuestas,
    }


def main():
    if not API_KEY:
        raise RuntimeError("Falta configurar la variable de entorno ODDS_API_KEY.")

    ahora_utc = datetime.now(timezone.utc)
    sports_url = f"https://api.the-odds-api.com/v4/sports/?{urllib.parse.urlencode({'apiKey': API_KEY})}"
    deportes, remaining, used = fetch_json(sports_url)

    oportunidades = []
    ligas_revisadas = 0

    if isinstance(deportes, list):
        for dep in deportes:
            if not dep.get("active"):
                continue
            sport_key = dep.get("key")
            if not sport_key:
                continue

            ligas_revisadas += 1
            odds_url = (
                f"https://api.the-odds-api.com/v4/sports/{urllib.parse.urlencode({'k': sport_key})[2:]}/odds/?"
                f"{urllib.parse.urlencode({'apiKey': API_KEY, 'regions': REGIONS, 'markets': MARKETS, 'oddsFormat': ODDS_FORMAT})}"
            )
            try:
                eventos, rem_now, used_now = fetch_json(odds_url)
                if rem_now is not None:
                    remaining = rem_now
                if used_now is not None:
                    used = used_now
                if isinstance(eventos, list):
                    for ev in eventos:
                        if not partido_en_ventana_proxima(ev, ahora_utc):
                            continue
                        arb = calcular_arbitraje_evento(ev)
                        if arb:
                            oportunidades.append(arb)
            except Exception as e:
                print(f"Aviso en {sport_key}: {e}")

    oportunidades.sort(key=lambda x: (x["inicio"], -x["ganancia_pct"]))

    salida = {
        "actualizado_utc": ahora_utc.strftime("%Y-%m-%d %H:%M UTC"),
        "ventana_horas": MAX_HORAS_ADELANTE,
        "ligas_revisadas": ligas_revisadas,
        "creditos_restantes": remaining,
        "creditos_usados": used,
        "total_oportunidades": len(oportunidades),
        "oportunidades": oportunidades,
    }

    with open("oportunidades.json", "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False, indent=2)

    print(f"Listo: {len(oportunidades)} oportunidades próximas en {ligas_revisadas} ligas. Restantes: {remaining}")


if __name__ == "__main__":
    main()
