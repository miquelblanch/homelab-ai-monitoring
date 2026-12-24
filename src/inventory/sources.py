"""sources — Adaptadores de lectura, uno por familia de componente
(FR-001 a FR-006). Todos son de solo lectura: ninguno modifica nada del
homelab (FR-016) — `_run_ro()` solo permite subcomandos de una lista
blanca (ver T040, tests/selftest/test_no_mutation.py).

Cada adaptador devuelve `list[RawComponente]`: un `Componente` (model.py)
más un diccionario `meta` de contexto propio de la fuente, que usa
`evaluate.py` para responder las tres preguntas — el `meta` no se
persiste tal cual, es efímero de una sola ejecución.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import _homelab_bridge as bridge
from .model import Componente

# ── Rutas reales del homelab (ver research.md) ──────────────────────────────

HA_ENTITY_REGISTRY = Path(
    os.environ.get(
        "HA_ENTITY_REGISTRY",
        "/Volumes/FastData/docker/homeassistant/.storage/core.entity_registry",
    )
)
SOCAT_RELAYS_JSON = Path(
    os.environ.get(
        "SOCAT_RELAYS_JSON",
        "/Volumes/FastData/homelab/docker/homelab-orchestrator/data/socat_relays.json",
    )
)
BACKUP_HEARTBEAT = Path(
    os.environ.get("BACKUP_HEARTBEAT", "/Volumes/Storage/backup/.backup-heartbeat")
)
HERMES_CRON_JOBS = Path(
    os.environ.get(
        "HERMES_CRON_JOBS",
        str(Path.home() / ".hermes/profiles/fermin/cron/jobs.json"),
    )
)
HERMES_GATEWAY_LABEL = "ai.hermes.gateway"
BESZEL_HOSTS_JSON = Path(
    os.environ.get(
        "BESZEL_HOSTS_JSON",
        "/Volumes/FastData/homelab/docker/homelab-orchestrator/data/beszel_hosts.json",
    )
)
# feature 003: mismo umbral que BESZEL_HOSTS_MAX_AGE_S en app.py — una sola
# fuente de verdad duplicada a propósito, mismo patrón ya aceptado para
# _TELEGRAM_HEARTBEAT_MAX_AGE_S en evaluate.py.
BESZEL_HUB_MAX_AGE_S = 900


@dataclass
class RawComponente:
    componente: Componente
    meta: dict = field(default_factory=dict)


# ── Subprocess de solo lectura, con lista blanca (FR-016, T040) ────────────

_READONLY_ALLOWLIST = {
    ("docker", "ps"),
    ("docker", "inspect"),
    ("launchctl", "list"),
}


def _run_ro(cmd: list[str], timeout: int = 15) -> str:
    """Ejecuta un subcomando de solo lectura. Nunca lanza excepción por
    fallos de entorno (docker caído, comando ausente...) — devuelve "".
    Si el comando no está en la lista blanca, es un error de programación
    (bug propio, no un fallo de entorno) y SÍ lanza — así T040 lo detecta
    en vez de dejar pasar en silencio un futuro `docker restart` por
    accidente."""
    key = (cmd[0], cmd[1] if len(cmd) > 1 else "")
    if key not in _READONLY_ALLOWLIST:
        raise RuntimeError(
            f"comando fuera de la lista blanca de solo lectura: {cmd!r} — FR-016"
        )
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        )
        return result.stdout if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


# ── FR-001: contenedores Docker ──────────────────────────────────────────


def docker_components() -> list[RawComponente]:
    out = _run_ro(["docker", "ps", "-a", "--format", "{{json .}}"])
    items: list[RawComponente] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            c = json.loads(line)
        except json.JSONDecodeError:
            continue
        nombre = c.get("Names", "").lstrip("/")
        if not nombre:
            continue
        labels = _parse_labels(c.get("Labels", ""))
        compose_service = labels.get("com.docker.compose.service")
        # Estable entre recreaciones: el nombre de servicio compose si
        # existe, si no el propio nombre del contenedor — nunca el ID
        # interno de Docker, que cambia en cada recreación (research.md §3).
        identificador = compose_service or nombre
        items.append(
            RawComponente(
                componente=Componente(
                    categoria="contenedor",
                    nombre_actual=nombre,
                    identificador_estable=identificador,
                ),
                meta={"status": c.get("Status", ""), "state": c.get("State", "")},
            )
        )
    return items


def _parse_labels(raw: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for pair in raw.split(","):
        if "=" in pair:
            k, _, v = pair.partition("=")
            result[k] = v
    return result


# ── FR-002: integraciones no-contenedor ─────────────────────────────────


def relay_components() -> list[RawComponente]:
    if not SOCAT_RELAYS_JSON.is_file():
        return []
    try:
        data = json.loads(SOCAT_RELAYS_JSON.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    items: list[RawComponente] = []
    for relay in data.get("relays", []):
        nombre = relay.get("name")
        if not nombre:
            continue
        items.append(
            RawComponente(
                componente=Componente(
                    categoria="integracion",
                    nombre_actual=f"Relay: {nombre}",
                ),
                meta={"ok": relay.get("ok"), "desc": relay.get("desc", "")},
            )
        )
    return items


def nextcloud_reminder_components() -> list[RawComponente]:
    # Granularidad de integración (no entidad por entidad, FR-002) — un
    # único componente. Caso 4 de BRIEFING.md: no se sabe todavía por qué
    # no llegan por Telegram; este inventario no lo diagnostica, solo
    # comprueba su cobertura.
    return [
        RawComponente(
            componente=Componente(
                categoria="integracion",
                nombre_actual="Recordatorios de Nextcloud (Tareas/Calendario)",
            ),
            meta={},
        )
    ]


def backup_components() -> list[RawComponente]:
    existe = BACKUP_HEARTBEAT.is_file()
    return [
        RawComponente(
            componente=Componente(
                categoria="integracion",
                nombre_actual="Backup diario (backup_diario_nvme.sh)",
            ),
            meta={"heartbeat_existe": existe},
        )
    ]


def launchagent_components() -> list[RawComponente]:
    items: list[RawComponente] = []
    out = _run_ro(["launchctl", "list"])
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        label = parts[2].strip()
        if not (
            label.startswith("amsterdam9.")
            or label == HERMES_GATEWAY_LABEL
            or label.startswith("com.homeassistant.")
        ):
            continue
        if label == HERMES_GATEWAY_LABEL:
            # El agente Hermes/Fermín es su propio componente (FR-006).
            continue
        items.append(
            RawComponente(
                componente=Componente(
                    categoria="integracion",
                    nombre_actual=label,
                    identificador_estable=label,  # las labels de launchd ya son estables
                ),
                meta={"pid": parts[0].strip(), "status": parts[1].strip()},
            )
        )

    if HERMES_CRON_JOBS.is_file():
        try:
            jobs = json.loads(HERMES_CRON_JOBS.read_text()).get("jobs", [])
        except (OSError, json.JSONDecodeError):
            jobs = []
        for job in jobs:
            nombre = job.get("name")
            if not nombre:
                continue
            items.append(
                RawComponente(
                    componente=Componente(
                        categoria="integracion",
                        nombre_actual=f"cron: {nombre}",
                        identificador_estable=job.get("id"),
                    ),
                    meta={"skill": job.get("skill")},
                )
            )
    return items


# ── FR-003: entidades de Home Assistant, cualquier dominio ──────────────

# feature 004: excepciones de seguridad a la regla de entity_category
# (evaluate.py::is_intentional) — fuera de alcance de ese feature, siguen
# evaluándose como brechas normales (spec.md, Assumptions).
# feature 006: battery_charging salió del set — confirmado con Miquel que
# estar cargando o no no es señal de salud por sí sola (2026-08-09); vuelve
# a caer bajo la regla general de entity_category=diagnostic.
ENTIDAD_HA_EXCEPCIONES_SEGURIDAD = {
    "binary_sensor.cerradura_amsterdam_9_battery_critical",
    "binary_sensor.caseta_tapo_p115_caseta_sobrecargado",
    "binary_sensor.tapo_p115_datacenter_sobrecargado",
    "binary_sensor.tapo_p115_mac_mini_sobrecargado",
}

# feature 006: automatizaciones que Miquel controla a mano y activa/
# desactiva a demanda — "on" no es su estado esperado, es una decisión
# suya del momento. Confirmado uno a uno el 2026-08-09:
#   - toldos (azimut 120°/280°, automatizacion_toldos on/off): las opera
#     a mano, algún día quizás las active de forma permanente.
#   - apagar_camaras: pendiente de arreglar más adelante, a propósito.
#   - sirena_comedor: no le gusta tenerla activa, algún día la activará.
#   - modo_vacaciones / modo_vacaciones_off: solo deben estar "on" cuando
#     esté de vacaciones — ahora mismo no lo está.
# ha_monitor.py sigue vigilándolas (por si su valor deja de coincidir con
# lo que él haya puesto a mano), pero no cuentan como brecha aquí.
ENTIDAD_HA_AUTOMATIZACIONES_MANUALES = {
    "automation.bajar_toldo_al_azimut_de_120deg",
    "automation.subir_toldos_en_acimut_280",
    "automation.automatizacion_toldos",
    "automation.automatizacion_toldos_off",
    "automation.apagar_camaras",
    "automation.sirena_comedor",
    "automation.modo_vacaciones",
    "automation.modo_vacaciones_off",
}

# feature 006: sondas de temperatura exterior del AC, "unknown" el
# 2026-08-09 — Miquel no tiene certeza de si la sonda física está
# instalada. Declarar disponibilidad ahora arriesgaría ruido falso
# permanente si nunca lo estuvo. Pendiente de confirmar; no se declara
# ningún estado esperado hasta entonces.
ENTIDAD_HA_PENDIENTE_CONFIRMAR = {
    "sensor.aacc_caseta_temperatura_exterior",
    "sensor.aacc_comedor_temperatura_exterior",
}

# feature 006: dispositivos que normalmente están apagados/en reposo — no
# tiene sentido declarar "disponible" como esperado, generaría alerta
# falsa cada vez que estén apagados de verdad (que es su estado normal).
# media_player.box_r_4k_plus_2 (Android TV): diagnosticado el 2026-08-09
# — el relay socat funciona (conecta), pero el propio TV rechaza la
# conexión en el puerto de control (unavailable desde el último reinicio
# de HA). No es un fallo de red ni de nuestra infraestructura.
ENTIDAD_HA_DISPOSITIVOS_NORMALMENTE_APAGADOS = {
    "media_player.box_r_4k_plus_2",
}

# 2026-08-10: "review_status" de Frigate no tiene un valor de reposo
# distinto de "unknown" — solo cambia cuando se cierra un item de
# revisión real (persona/coche detectado y confirmado). Diagnosticado en
# vivo con Miquel: las dos cámaras estaban conectadas y detectando de
# verdad (salón a 19.6 FPS de inferencia real, confirmado contra
# /api/stats de Frigate), pero sin nadie pasando por delante no hay nada
# que revisar — "unknown" persistente ahí no es un fallo, es la ausencia
# de eventos. El check correspondiente se retiró de ha_monitor.py a la
# vez que se añadió esta regla (mismo criterio que jellyfin más abajo).
ENTIDAD_HA_FRIGATE_SIN_ESTADO_DE_REPOSO = {
    "sensor.camara_cocina_review_status",
    "sensor.camara_salon_review_status",
}

# 2026-10-31: por sufijo y no por nombre, para que valga para cualquier
# cámara nueva sin escribir aquí su identificador (repo público: nada de
# nombres ligados a dispositivos de seguridad física).
#   - sensor.*_review_status (Frigate): igual que la lista de arriba.
#   - select.*_move_to_preset / *_patrol_mode (cámaras Tapo con movimiento):
#     sin presets guardados están siempre «unavailable»/«unknown». La salud
#     de la cámara ya la vigilan sus otras entidades.
ENTIDAD_HA_SUFIJOS_SIN_ESTADO_DE_REPOSO = ("_review_status", "_move_to_preset", "_patrol_mode")

# 2026-11-07: caldera por la nube de Vaillant (integración «mypyllant»). Su
# salud la vigila ha_monitor.py con un check padre (la calefacción
# disponible) y dos hijos (avería y presión): si la nube cae, un solo aviso.
# El resto de sus ~40 entidades (horarios, curva, firmware, consumos...) no
# tienen un estado esperado propio, igual que las sesiones de Jellyfin.
ENTIDAD_HA_PLATAFORMAS_VIGILADAS_POR_PADRE = {"mypyllant"}

# 2026-12-14 (#300): dispositivos ESPHome cuya salud vigila un check padre de
# ha_monitor.py (que el aparato responda). Sus medidas (corrientes, tensiones,
# minutos sin respuesta, último corte) no tienen un estado esperado propio:
# si el aparato cae, avisa el padre. Por prefijo de entity_id (sin dominio).
ENTIDAD_HA_PREFIJOS_VIGILADOS_POR_PADRE = ("datacenter_cuidador_de_las_pi_",)

# 2026-12-24: sensores de eventos ONVIF que creó tapo_control 7.4.0. Solo
# cambian cuando la cámara detecta algo, y quedan «unavailable» con la
# privacidad puesta o la cámara apagada: no tienen un estado esperado propio.
# La salud de las cámaras la vigilan sus otras entidades. Por sufijo y
# limitado a esa plataforma, para que valga para cualquier cámara nueva.
ENTIDAD_HA_SUFIJOS_EVENTOS_ONVIF = (
    "_cell_motion_detection",
    "_tamper_detection",
    "_intrusion",
    "_line_detector_crossed",
    "_person_detection",
    "_tpsmart_event",
)

# 2026-11-07: ayudantes calculados a partir de otra entidad que ya está
# vigilada — no tienen salud propia: si falla su origen, avisa el origen.
ENTIDAD_HA_DERIVADAS = {
    "switch.calefaccion_encendida",                                   # de la calefacción
    "sensor.cocina_sal_descalcificador_sal_descalcificador_media_1_h",  # media de 1 h del sensor de sal
}

# feature 004: FALLBACK, no fuente de verdad — entidad_ha_frigate() usa
# esto solo si ha_monitor.CHECKS todavía no tiene las 33 entradas de
# Frigate (antes de desplegar la historia de Frigate de ese feature). En
# cuanto esa lista en vivo deja de estar vacía, manda ella y esta copia
# queda inerte (research.md de 004, nota de sincronización — hallazgo M1
# de /speckit-analyze, 2026-08-09).
_ENTIDAD_HA_FRIGATE_FALLBACK = {
    "binary_sensor.camara_cocina_all_occupancy",
    "binary_sensor.camara_cocina_motion",
    "binary_sensor.camara_cocina_person_occupancy",
    "binary_sensor.camara_salon_all_occupancy",
    "binary_sensor.camara_salon_motion",
    "binary_sensor.camara_salon_person_occupancy",
    "camera.camara_cocina",
    "camera.camara_salon",
    "image.camara_cocina_person",
    "image.camara_salon_person",
    "sensor.camara_cocina_all_active_count",
    "sensor.camara_cocina_all_count",
    "sensor.camara_cocina_person_active_count",
    "sensor.camara_cocina_person_count",
    "sensor.camara_cocina_review_status",
    "sensor.camara_salon_all_active_count",
    "sensor.camara_salon_all_count",
    "sensor.camara_salon_person_active_count",
    "sensor.camara_salon_person_count",
    "sensor.camara_salon_review_status",
    "switch.camara_cocina_detect",
    "switch.camara_cocina_motion",
    "switch.camara_cocina_recordings",
    "switch.camara_cocina_review_alerts",
    "switch.camara_cocina_review_detections",
    "switch.camara_cocina_snapshots",
    "switch.camara_salon_detect",
    "switch.camara_salon_motion",
    "switch.camara_salon_recordings",
    "switch.camara_salon_review_alerts",
    "switch.camara_salon_review_detections",
    "switch.camara_salon_snapshots",
    "update.frigate_server",
}


def entidad_ha_frigate() -> set[str]:
    """Entidades de Frigate para is_intentional() — prioriza la lista en
    vivo de ha_monitor.CHECKS; cae al fallback fijo mientras esa lista
    esté vacía, para no acoplar la regla de entity_category (User Story
    1 de feature 004) al despliegue de la historia de Frigate (User
    Story 3 de la misma feature)."""
    return bridge.ha_monitor_conditional_entities() or _ENTIDAD_HA_FRIGATE_FALLBACK


def ha_entity_components() -> list[RawComponente]:
    if not HA_ENTITY_REGISTRY.is_file():
        return []
    try:
        registry = json.loads(HA_ENTITY_REGISTRY.read_text())
    except (OSError, json.JSONDecodeError):
        return []
    entities = registry.get("data", {}).get("entities", [])

    # feature 006: algunas integraciones (androidtv_remote, HACS,
    # mobile_app) reutilizan el mismo unique_id en varias entidades del
    # mismo dispositivo (p.ej. remote.box_r_4k_plus y
    # media_player.box_r_4k_plus_2 comparten "22:22:15:c3:0b:83").
    # identity.py empareja por identificador_estable — si dos entidades
    # de esta misma lectura comparten uno, ese id no identifica de forma
    # única a ninguna de las dos y las mezclaría en el mismo componente
    # (hallazgo real: remote.box_r_4k_plus aparecía como "brecha zombie"
    # sin motivo, encontrado y corregido el 2026-08-09). Para esas
    # entidades concretas, no se propaga el unique_id — caen al
    # emparejamiento por nombre en vez de arriesgar una mezcla.
    conteo_unique_id: dict[str, int] = {}
    for entity in entities:
        uid = entity.get("unique_id")
        if uid:
            conteo_unique_id[uid] = conteo_unique_id.get(uid, 0) + 1

    items: list[RawComponente] = []
    for entity in entities:
        entity_id = entity.get("entity_id")
        if not entity_id:
            continue
        uid = entity.get("unique_id")
        id_estable = uid if uid and conteo_unique_id.get(uid, 0) == 1 else None
        items.append(
            RawComponente(
                componente=Componente(
                    categoria="entidad_ha",
                    nombre_actual=entity_id,
                    identificador_estable=id_estable,
                ),
                meta={
                    "platform": entity.get("platform"),
                    "disabled_by": entity.get("disabled_by"),
                    "entity_category": entity.get("entity_category"),
                },
            )
        )
    return items


# ── FR-004: la propia infraestructura de monitorización ─────────────────


def _beszel_hub_sano() -> bool:
    """Feature 003: ¿tiene el hub de Beszel al menos un sistema con dato
    fresco en `hub_systems`? Mismo fichero y mismo umbral que ya usa
    `app.py` (`get_beszel_hub_status()`) — duplicado a propósito, límite
    de este repo (no se puede `import` el dashboard, que vive fuera).
    Sin datos, sin fichero, o los tres viejos a la vez → no sano
    (Principio II: dato ausente no cuenta como sano)."""
    try:
        data = json.loads(BESZEL_HOSTS_JSON.read_text())
        hub_systems = data.get("hub_systems", {})
    except (OSError, json.JSONDecodeError):
        return False

    if not hub_systems:
        return False

    now = datetime.now().timestamp()
    for updated_raw in hub_systems.values():
        try:
            updated_ts = datetime.fromisoformat(
                str(updated_raw).replace(" ", "T").replace("Z", "+00:00")
            ).timestamp()
        except ValueError:
            continue
        if now - updated_ts <= BESZEL_HUB_MAX_AGE_S:
            return True  # al menos uno fresco → el hub no está "roto"
    return False


def monitoring_infra_components() -> list[RawComponente]:
    # Los scripts/pipelines de monitorización en sí mismos — no lo que
    # vigilan (eso son los componentes de las otras familias).
    #
    # "amsterdam9.health" ya no aparece aquí: `CLAUDE.md` lo documenta como
    # si fuera su propio LaunchAgent de 5 min, pero `launchctl list` no
    # muestra ninguno con ese nombre exacto — solo los `health.*`
    # (docker/ha/dns-pi/telegram). Era una imprecisión del documento
    # general, heredada aquí sin comprobar contra el sistema real
    # (encontrado arreglando los gaps de infra_monitorizacion, 2026-08-08).
    nombres = [
        "docker_monitor.py",
        "ha_monitor.py",
        "verify_backups.py",
        "dns_pi_monitor.py",
        "heartbeat.py",
        "Beszel (hub)",
    ]
    return [
        RawComponente(
            componente=Componente(
                categoria="infra_monitorizacion",
                nombre_actual=nombre,
            ),
            # feature 003: "Beszel (hub)" lleva su propio dato de vigilancia
            # (hub_sano) — el resto sigue sin meta, se decide por latido
            # en evaluate.py (_INFRA_HEARTBEAT_JOBS).
            meta={"hub_sano": _beszel_hub_sano()} if nombre == "Beszel (hub)" else {},
        )
        for nombre in nombres
    ]


# ── FR-005: hosts físicos distintos del Mac Mini ─────────────────────────


def external_host_components() -> list[RawComponente]:
    # Identificados por el software que alojan, no por IP — spec.md
    # Assumptions, política de saneado del repo.
    nombres = [
        "Host de Uptime Kuma",
        "Host de AdGuard Home (DNS primario)",
    ]
    return [
        RawComponente(
            componente=Componente(categoria="host_externo", nombre_actual=nombre),
            meta={},
        )
        for nombre in nombres
    ]


# ── FR-006: Hermes/Fermín y el canal de Telegram, por separado ────────


def hermes_and_telegram_components() -> list[RawComponente]:
    out = _run_ro(["launchctl", "list"])
    hermes_activo = any(
        line.split("\t")[2].strip() == HERMES_GATEWAY_LABEL
        for line in out.splitlines()
        if line.count("\t") >= 2
    )
    return [
        RawComponente(
            componente=Componente(
                categoria="hermes",
                nombre_actual="Agente Hermes/Fermín",
                identificador_estable=HERMES_GATEWAY_LABEL,
            ),
            meta={"launchagent_cargado": hermes_activo},
        ),
        RawComponente(
            componente=Componente(
                categoria="telegram",
                nombre_actual="Canal de entrega de Telegram",
            ),
            meta={},
        ),
    ]


# ── Todas las familias juntas (User Story 1) ─────────────────────────────

ALL_ADAPTERS = (
    docker_components,
    relay_components,
    nextcloud_reminder_components,
    backup_components,
    launchagent_components,
    ha_entity_components,
    monitoring_infra_components,
    external_host_components,
    hermes_and_telegram_components,
)


def all_components() -> list[RawComponente]:
    items: list[RawComponente] = []
    for adapter in ALL_ADAPTERS:
        items.extend(adapter())
    return items
