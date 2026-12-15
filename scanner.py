import json
import os
from datetime import datetime, timezone, timedelta
import urllib.request
import urllib.parse

API_KEY = os.environ.get("ODDS_API_KEY", "").strip()
REGIONS = "eu,uk"
# 3 mercados en simultáneo para tener más opciones
MARKETS = "h2h,totals,spreads"
ODDS_FORMAT = "decimal"

# Ventana de partidos próximos: hasta 6 horas adelante
MINUTOS_TOLERANCIA_INICIO = 0
MAX_HORAS_ADELANTE = 6

# Filtros de ganancia realista
CASAS_PERMITIDAS = []
GANANCIA_MIN_PCT = 1.0
GANANCIA_MAX_PCT = 10.0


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


def evaluar_grupo_mercado(evento, tipo_mercado, mejores_por_opcion, casas_usadas):
    if len(mejores_por_opcion) < 2 or len(casas_usadas) < 2:
        return None

    suma_inversa = sum(1.0 / item["cuota"] for item in mejores_por_opcion.values())
    if suma_inversa >= 1.0:
        return None

    ganancia_pct = ((1.0 / suma_inversa) - 1.0) * 100.0
    if ganancia_pct < GANANCIA_MIN_PCT or ganancia_pct > GANANCIA_MAX_PCT:
        return None

    apuestas = []
    for item in mejores_por_opcion.values():
        proporcion_stake = ((1.0 / item["cuota"]) / suma_inversa) * 100.0
        apuestas.append({
            "resultado": item["etiqueta"],
            "casa": item["casa"],
            "cuota": round(item["cuota"], 3),
            "porcentaje_stake": round(proporcion_stake, 2),
        })

    return {
        "deporte": evento.get("sport_title") or evento.get("sport_key") or "Deporte",
        "mercado": tipo_mercado,
        "partido": f"{evento.get('home_team', 'Local')} vs {evento.get('away_team', 'Visitante')}",
        "inicio": evento.get("commence_time", ""),
        "ganancia_pct": round(ganancia_pct, 2),
        "apuestas": apuestas,
    }


def calcular_arbitrajes_evento(evento):
    bookmakers = evento.get("bookmakers") or []
    if not bookmakers:
        return []

    resultados_evento = []
    mejores_h2h = {}
    casas_h2h = set()
    grupos_lineas = {}

    for casa in bookmakers:
        nombre_casa = casa.get("title") or casa.get("key") or ""
        if not nombre_casa or not casa_habilitada(nombre_casa):
            continue

        for mercado in (casa.get("markets") or []):
            m_key = mercado.get("key")
            outcomes = mercado.get("outcomes") or []

            if m_key == "h2h":
                for op in outcomes:
                    nombre_op = op.get("name")
                    cuota = op.get("price")
                    if not nombre_op or not isinstance(cuota, (int, float)) or cuota <= 1.01:
                        continue
                    if nombre_op not in mejores_h2h or cuota > mejores_h2h[nombre_op]["cuota"]:
                        mejores_h2h[nombre_op] = {
                            "etiqueta": nombre_op,
                            "casa": nombre_casa,
                            "cuota": float(cuota),
                        }
                        casas_h2h.add(nombre_casa)

            elif m_key == "totals":
                for op in outcomes:
                    nombre_op = op.get("name")
                    punto = op.get("point")
                    cuota = op.get("price")
                    if nombre_op not in ("Over", "Under") or punto is None or not isinstance(cuota, (int, float)) or cuota <= 1.01:
                        continue
                    clave_linea = f"totals_{punto}"
                    grupos_lineas.setdefault(clave_linea, {"tipo": f"Total ({punto})", "mejores": {}, "casas": set()})
                    etiqueta = f"{'Más de' if nombre_op == 'Over' else 'Menos de'} {punto}"
                    actual = grupos_lineas[clave_linea]["mejores"].get(nombre_op)
                    if not actual or cuota > actual["cuota"]:
                        grupos_lineas[clave_linea]["mejores"][nombre_op] = {
                            "etiqueta": etiqueta,
                            "casa": nombre_casa,
                            "cuota": float(cuota),
                        }
                        grupos_lineas[clave_linea]["casas"].add(nombre_casa)

            elif m_key == "spreads":
                for op in outcomes:
                    nombre_op = op.get("name")
                    punto = op.get("point")
                    cuota = op.get("price")
                    if not nombre_op or punto is None or not isinstance(cuota, (int, float)) or cuota <= 1.01:
                        continue
                    linea_abs = abs(float(punto))
                    clave_linea = f"spreads_{linea_abs}"
                    grupos_lineas.setdefault(clave_linea, {"tipo": f"Hándicap ({linea_abs})", "mejores": {}, "casas": set()})
                    signo = "+" if float(punto) > 0 else ""
                    etiqueta = f"{nombre_op} ({signo}{punto})"
                    actual = grupos_lineas[clave_linea]["mejores"].get(nombre_op)
                    if not actual or cuota > actual["cuota"]:
                        grupos_lineas[clave_linea]["mejores"][nombre_op] = {
                            "etiqueta": etiqueta,
                            "casa": nombre_casa,
                            "cuota": float(cuota),
                        }
                        grupos_lineas[clave_linea]["casas"].add(nombre_casa)

    arb_h2h = evaluar_grupo_mercado(evento, "Ganador (1X2 / ML)", mejores_h2h, casas_h2h)
    if arb_h2h:
        resultados_evento.append(arb_h2h)

    for grupo in grupos_lineas.values():
        arb_linea = evaluar_grupo_mercado(evento, grupo["tipo"], grupo["mejores"], grupo["casas"])
        if arb_linea:
            resultados_evento.append(arb_linea)

    return resultados_evento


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
                        arbs = calcular_arbitrajes_evento(ev)
                        oportunidades.extend(arbs)
            except Exception as e:
                print(f"Aviso en {sport_key}: {e}")

    oportunidades.sort(key=lambda x: x["ganancia_pct"], reverse=True)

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

    print(f"Listo: {len(oportunidades)} oportunidades en {ligas_revisadas} ligas. Restantes: {remaining}")


if __name__ == "__main__":
    main()
