#!/usr/bin/env python3
"""Arma lugares del buscador a partir del DENUE de INEGI (Oaxaca, entidad 20).

Fuente pública y oficial: Directorio Estadístico Nacional de Unidades
Económicas (DENUE), descarga masiva en CSV. No se usa ninguna otra fuente ni
datos de otras apps. De cada negocio sólo se toman colonia, coordenadas,
actividad y, para instituciones públicas, su nombre. Nunca teléfonos, correos
ni razones sociales.

Qué sale:
  * Colonias, barrios, fraccionamientos, unidades y pueblos/agencias: centro
    (mediana) de los negocios registrados en ese asentamiento. Se exigen al
    menos 3 negocios y que estén juntos (si no, el centro no es confiable).
  * Escuelas desde secundaria (y primarias públicas), universidades.
  * Hospitales y clínicas del sector público.
  * Plazas comerciales y mercados (por el centro comercial del DENUE).

Todo se filtra a la zona que cubren las rutas (a pie desde alguna parada) y
se cruza con los lugares editoriales existentes: esos no se tocan y no se
duplican.

Uso:
  python3 -I scripts/places/denue_a_lugares.py --denue denue_20.csv \
      --rutas rutas --base places/lugares.geojson --salida places/lugares.geojson \
      --reporte reporte_lugares.md
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import statistics
import sys
import unicodedata
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

FUENTE_DENUE = 'INEGI DENUE 11/2026'
MAX_BYTES = 1_900_000  # el contrato Places V1 admite 2 MiB
MAX_METROS_PARADA = 1500.0

# Asentamientos: tipo DENUE -> (categoría, prefijo para alias)
TIPOS_ZONA = {
    'COLONIA': 'Colonia',
    'BARRIO': 'Barrio',
    'FRACCIONAMIENTO': 'Fraccionamiento',
    'UNIDAD HABITACIONAL': 'Unidad Habitacional',
    'CONJUNTO HABITACIONAL': 'Conjunto Habitacional',
    'RESIDENCIAL': 'Residencial',
    'AMPLIACIÓN': 'Ampliación',
    'AMPLIACION': 'Ampliación',
    'SECCIÓN': 'Sección',
    'SECCION': 'Sección',
    'CONDOMINIO': 'Condominio',
    'VILLA': 'Villa',
    'PRIVADA': 'Privada',
    'ZONA CENTRO': 'Zona Centro',
    'CENTRO': 'Centro',
}
TIPOS_PUEBLO = {
    'PUEBLO': 'Pueblo',
    'AGENCIA': 'Agencia',
    'RANCHERÍA': 'Ranchería',
    'RANCHERIA': 'Ranchería',
    'EJIDO': 'Ejido',
    'PARAJE': 'Paraje',
    'LOCALIDAD': 'Localidad',
    'AGENCIA': 'Agencia',
}
NOMBRES_VACIOS = {'', 'NINGUNO', 'NINGUNA', 'SIN NOMBRE', 'S/N', 'NA', 'N/A', 'OTRO', 'OTRA'}

# SCIAN 2023 (DENUE): instituciones que la gente busca como destino.
ESCUELAS = {
    '611122': 'Primaria',  # primarias del sector público
    '611131': 'Secundaria', '611132': 'Secundaria',
    '611141': 'Secundaria técnica', '611142': 'Secundaria técnica',
    '611151': 'Escuela técnica', '611152': 'Escuela técnica',
    '611161': 'Bachillerato', '611162': 'Bachillerato',
    '611171': 'Escuela', '611172': 'Escuela',
    '611311': 'Universidad', '611312': 'Universidad',
}
SALUD = {
    '622111': 'Hospital', '622112': 'Hospital',
    '622211': 'Hospital', '622212': 'Hospital',
    '622311': 'Hospital', '622312': 'Hospital',
    '621112': 'Centro de salud',  # consultorios del sector público
    '621114': 'Clínica',
    '621116': 'Clínica',
}
TIPOS_CENTRO_PLAZA = {'CENTRO COMERCIAL', 'PLAZA COMERCIAL', 'PLAZA', 'CORREDOR COMERCIAL'}
TIPOS_CENTRO_MERCADO = {'MERCADO', 'MERCADO PÚBLICO', 'MERCADO PUBLICO', 'CENTRAL DE ABASTO'}

MINUSCULAS = {'de', 'del', 'la', 'las', 'los', 'el', 'y', 'e', 'en', 'a', 'al', 'o', 'u'}
ROMANOS = re.compile(r'^(?=[IVXLC]+$)M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})$')
SIGLAS = {'IMSS', 'ISSSTE', 'UABJO', 'ITO', 'IEBO', 'CECYTE', 'CBTIS', 'CETIS', 'CONALEP',
          'COBAO', 'UTVCO', 'UMF', 'DIF', 'IEEPO', 'CBTA', 'CEDART', 'ICEO', 'URSE',
          'UNAM', 'IPN', 'UPN', 'ENBIO', 'ENEO', 'TEC', 'IMMO', 'SEDENA', 'CRIT',
          'UNID', 'UNIVAS', 'ADO', 'ESEF', 'CAM', 'USAER', 'CENDI', 'CAPASITS'}


# El DENUE a menudo escribe sin acentos: se corrigen las palabras más comunes
# de nombres de escuelas, hospitales y colonias (sólo palabras completas).
ACENTOS = {w.replace('á', 'a').replace('é', 'e').replace('í', 'i').replace('ó', 'o').replace('ú', 'u'): w for w in [
    'tecnológico', 'tecnológica', 'técnica', 'técnico', 'educación', 'básica', 'básico', 'clínica', 'médico',
    'médica', 'pública', 'público', 'número', 'núm', 'juárez', 'lázaro', 'cárdenas', 'josé', 'maría', 'martín',
    'sebastián', 'agustín', 'andrés', 'ángeles', 'jesús', 'tomás', 'nicolás', 'ramón', 'simón', 'josefa',
    'policía', 'unión', 'revolución', 'independencia', 'constitución', 'educativo', 'pedagógica', 'psicología',
    'ingeniería', 'tecnología', 'tecnologías', 'informática', 'administración', 'comunicación', 'estatal',
    'méxico', 'mexicana', 'américa', 'américas', 'atención', 'integración', 'rehabilitación', 'formación',
    'capacitación', 'investigación', 'superación', 'oaxaqueño', 'oaxaqueña', 'jardín', 'colón', 'león', 'avilés',
    'gómez', 'gonzález', 'hernández', 'martínez', 'rodríguez', 'sánchez', 'pérez', 'lópez', 'garcía', 'ramírez',
    'díaz', 'ordáz', 'ordaz', 'xoxocotlán', 'tlalixtac', 'huayápam', 'atzompa', 'etla', 'cuilápam', 'zaachila',
    'ixcotel', 'mexicapan', 'candiani', 'donají', 'xochimilco', 'trinidad', 'ánimas', 'loma', 'lomas', 'pacífico',
    'ciudad', 'judicial', 'emiliano', 'álvaro', 'obregón', 'magón', 'víctor', 'héctor', 'raúl', 'rubén', 'efraín',
    'núcleos', 'básicos', 'sección', 'telesecundaria', 'bilingüe', 'música', 'artística', 'física', 'química', 'economía', 'contaduría', 'enfermería', 'odontología',
]}
OFICINAS = re.compile(r'\b(ORGANO INTERNO|SUBDELEGACION|DELEGACION|OFICINA|COORDINACION|JEFATURA|SUPERVISION|'
                      r'DIRECCION|SINDICATO|ALMACEN|AREA DE|DEPARTAMENTO|ZONA ESCOLAR|SECTOR ESCOLAR)\b')
PREFIJOS_AGENCIA = re.compile(r'^(AGENCIA\s+(MUNICIPAL|DE\s+POL[IÍ]C[IÍ]A)(\s+DE)?|AGENCIA(\s+DE)?)\s+', re.I)


def con_acentos(texto: str) -> str:
    def cambia(m):
        w = m.group(0)
        bueno = ACENTOS.get(w.lower())
        if not bueno:
            return w
        return bueno.capitalize() if w[:1].isupper() else bueno
    return re.sub(r"[A-Za-zÁÉÍÓÚáéíóúÑñÜü]+", cambia, texto)


def sin_acentos(texto: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFD', texto)
                   if unicodedata.category(c) != 'Mn')


def normal(texto: str) -> str:
    t = sin_acentos(texto).lower()
    t = re.sub(r'[^a-z0-9ñ ]+', ' ', t)
    return re.sub(r'\s+', ' ', t).strip()


def titulo(texto: str) -> str:
    """«SAN FELIPE DEL AGUA» -> «San Felipe del Agua»."""
    palabras = re.sub(r'\s+', ' ', texto.strip()).split(' ')
    salida = []
    for i, p in enumerate(palabras):
        limpia = p.strip('.,()"\'')
        if not limpia:
            continue
        if limpia.upper() in SIGLAS or ROMANOS.match(limpia.upper()) or re.match(r'^\d', limpia):
            salida.append(p.upper())
        elif i > 0 and limpia.lower() in MINUSCULAS:
            salida.append(p.lower())
        else:
            salida.append(p[:1].upper() + p[1:].lower())
    return con_acentos(' '.join(salida))


def metros(a_lat: float, a_lng: float, b_lat: float, b_lng: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lng - a_lng)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def id_de(prefijo: str, *partes: str) -> str:
    base = '_'.join(re.sub(r'[^A-Z0-9]+', '_', sin_acentos(p).upper()).strip('_') for p in partes if p)
    base = re.sub(r'_+', '_', base)[:100].strip('_')
    return f'PL_{prefijo}_{base}'


# ── lectura ─────────────────────────────────────────────────────────────────

def leer_denue(ruta: Path):
    """CSV del DENUE (suelto o dentro del zip), en latin-1 o UTF-8."""
    if ruta.suffix.lower() == '.zip':
        with zipfile.ZipFile(ruta) as z:
            nombres = [n for n in z.namelist()
                       if n.lower().endswith('.csv') and 'diccionario' not in n.lower()]
            for nombre in nombres:
                yield from _filas(z.read(nombre))
        return
    yield from _filas(ruta.read_bytes())


def _filas(crudo: bytes):
    try:
        texto = crudo.decode('utf-8-sig')
    except UnicodeDecodeError:
        texto = crudo.decode('latin-1')
    lector = csv.DictReader(io.StringIO(texto))
    for fila in lector:
        yield {(k or '').strip().lower(): (v or '').strip() for k, v in fila.items()}


@dataclass
class Parada:
    id: str
    nombre: str
    ruta: str
    lat: float
    lng: float


def leer_paradas(carpeta: Path) -> list[Parada]:
    paradas = []
    for archivo in sorted(carpeta.glob('*.json')):
        if archivo.name == 'indice.json':
            continue
        d = json.loads(archivo.read_text(encoding='utf-8'))
        for p in d.get('paradas', []):
            paradas.append(Parada(p['id'], p.get('nombre', ''), d['id'], float(p['lat']), float(p['lng'])))
    return paradas


class Cercania:
    """Parada más cercana con una rejilla simple (sin dependencias)."""

    def __init__(self, paradas: list[Parada], celda: float = 0.01):
        self.celda = celda
        self.rejilla: dict[tuple[int, int], list[Parada]] = defaultdict(list)
        for p in paradas:
            self.rejilla[self._clave(p.lat, p.lng)].append(p)

    def _clave(self, lat: float, lng: float) -> tuple[int, int]:
        return int(math.floor(lat / self.celda)), int(math.floor(lng / self.celda))

    def mas_cercana(self, lat: float, lng: float) -> tuple[Parada | None, float]:
        ci, cj = self._clave(lat, lng)
        mejor, dist = None, math.inf
        for di in (-2, -1, 0, 1, 2):
            for dj in (-2, -1, 0, 1, 2):
                for p in self.rejilla.get((ci + di, cj + dj), ()):
                    d = metros(lat, lng, p.lat, p.lng)
                    if d < dist:
                        mejor, dist = p, d
        return mejor, dist


# ── armado ──────────────────────────────────────────────────────────────────

@dataclass
class Candidato:
    id: str
    nombre: str
    categoria: str
    lat: float
    lng: float
    municipio: str
    localidad: str
    aliases: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    clase: str = ''
    muestras: int = 1
    parada: str = ''
    metros_parada: float = 0.0


def coord(fila) -> tuple[float, float] | None:
    try:
        lat, lng = float(fila.get('latitud', '')), float(fila.get('longitud', ''))
    except ValueError:
        return None
    if not (15.5 < lat < 18.7 and -98.6 < lng < -93.8):
        return None
    return lat, lng


def centro(puntos: list[tuple[float, float]]) -> tuple[float, float, float]:
    """Mediana y dispersión (metros, mediana de la distancia al centro)."""
    lat = statistics.median(p[0] for p in puntos)
    lng = statistics.median(p[1] for p in puntos)
    disp = statistics.median(metros(lat, lng, a, b) for a, b in puntos)
    return lat, lng, disp


def unicos(items) -> list[str]:
    vistos, salida = set(), []
    for i in items:
        i = re.sub(r'\s+', ' ', i.replace('|', ' ')).strip()
        if i and i.lower() not in vistos and len(i) <= 200:
            vistos.add(i.lower())
            salida.append(i)
    return salida[:24]


def armar(filas, paradas: list[Parada], *, min_negocios: int = 3,
          max_dispersion: float = 700.0, max_metros: float = MAX_METROS_PARADA):
    cerca = Cercania(paradas)
    lat_min = min(p.lat for p in paradas) - 0.02
    lat_max = max(p.lat for p in paradas) + 0.02
    lng_min = min(p.lng for p in paradas) - 0.02
    lng_max = max(p.lng for p in paradas) + 0.02

    asentamientos: dict[tuple[str, str, str], list] = defaultdict(list)
    centros: dict[tuple[str, str, str], list] = defaultdict(list)
    instituciones: list[Candidato] = []
    descartes = defaultdict(int)

    for fila in filas:
        c = coord(fila)
        if c is None:
            descartes['sin coordenadas'] += 1
            continue
        lat, lng = c
        if not (lat_min <= lat <= lat_max and lng_min <= lng <= lng_max):
            continue
        municipio = titulo(fila.get('municipio', ''))
        localidad = titulo(fila.get('localidad', ''))
        tipo = (fila.get('tipo_asent') or '').upper().strip()
        nombre_asent = (fila.get('nomb_asent') or '').strip()
        if nombre_asent.upper() not in NOMBRES_VACIOS and (tipo in TIPOS_ZONA or tipo in TIPOS_PUEBLO):
            agencia = bool(PREFIJOS_AGENCIA.match(nombre_asent))
            base = PREFIJOS_AGENCIA.sub('', nombre_asent).strip() or nombre_asent
            asentamientos[(municipio, normal(base))].append(
                (lat, lng, localidad, 'AGENCIA' if agencia else tipo, base.upper(), nombre_asent.upper()))
        tipo_cc = (fila.get('tipocencom') or '').upper().strip()
        nombre_cc = (fila.get('nom_cencom') or '').strip()
        if nombre_cc and nombre_cc.upper() not in NOMBRES_VACIOS and (
                tipo_cc in TIPOS_CENTRO_PLAZA or tipo_cc in TIPOS_CENTRO_MERCADO):
            centros[(municipio, tipo_cc, nombre_cc.upper())].append((lat, lng, localidad))

        codigo = (fila.get('codigo_act') or '').strip()
        clase = ESCUELAS.get(codigo) or SALUD.get(codigo)
        if clase and OFICINAS.search(sin_acentos(fila.get('nom_estab', '')).upper()):
            descartes['oficina, no destino'] += 1
            clase = None
        if clase:
            nombre = titulo(fila.get('nom_estab', ''))
            if not nombre or normal(nombre) in {'escuela', 'hospital', 'clinica', 'centro de salud'}:
                descartes['institución sin nombre'] += 1
                continue
            prefijo = 'ESC' if codigo in ESCUELAS else 'SALUD'
            colonia = titulo(nombre_asent) if nombre_asent.upper() not in NOMBRES_VACIOS else ''
            instituciones.append(Candidato(
                id=id_de(prefijo, nombre, colonia or localidad),
                nombre=nombre,
                categoria='institucion',
                lat=lat, lng=lng, municipio=municipio, localidad=localidad,
                aliases=unicos([nombre, f'{nombre} {colonia}'.strip()]),
                keywords=unicos([clase.lower(), colonia.lower(), municipio.lower(),
                                 'escuela' if prefijo == 'ESC' else 'salud']),
                clase=f'{clase}|{colonia}',
            ))

    salida: list[Candidato] = []
    for (municipio, _), puntos in asentamientos.items():
        if len(puntos) < min_negocios:
            descartes['colonia con pocos negocios'] += 1
            continue
        lat, lng, disp = centro([(p[0], p[1]) for p in puntos])
        if disp > max_dispersion:
            descartes['colonia dispersa'] += 1
            continue
        localidad = statistics.mode(p[2] for p in puntos)
        tipo = statistics.mode(p[3] for p in puntos)
        nombre = statistics.mode(p[4] for p in puntos)
        originales = sorted({titulo(p[5]) for p in puntos if p[5] != p[4]})
        bonito = titulo(nombre)
        es_pueblo = tipo in TIPOS_PUEBLO
        prefijo_tipo = (TIPOS_PUEBLO if es_pueblo else TIPOS_ZONA)[tipo]
        aliases = [bonito, f'{prefijo_tipo} {bonito}', *originales[:3]]
        if tipo == 'COLONIA':
            aliases.append(f'Col. {bonito}')
        if tipo == 'FRACCIONAMIENTO':
            aliases.append(f'Fracc. {bonito}')
        if tipo == 'BARRIO' and not normal(bonito).startswith(('el ', 'la ', 'los ', 'las ')):
            aliases.append(f'Barrio de {bonito}')
        salida.append(Candidato(
            id=id_de('ASENT', bonito, municipio),
            nombre=bonito,
            categoria='pueblo' if es_pueblo else 'zonaUrbana',
            lat=lat, lng=lng, municipio=municipio, localidad=localidad,
            aliases=unicos(aliases),
            keywords=unicos([prefijo_tipo.lower(), municipio.lower(), localidad.lower()]),
            clase=prefijo_tipo, muestras=len(puntos),
        ))
    for (municipio, tipo, nombre), puntos in centros.items():
        if len(puntos) < min_negocios:
            continue
        lat, lng, disp = centro([(a, b) for a, b, _ in puntos])
        if disp > 400:
            descartes['plaza dispersa'] += 1
            continue
        bonito = titulo(nombre)
        mercado = tipo in TIPOS_CENTRO_MERCADO
        salida.append(Candidato(
            id=id_de('MERCADO' if mercado else 'PLAZA', bonito, municipio),
            nombre=bonito,
            categoria='mercado' if mercado else 'zonaUrbana',
            lat=lat, lng=lng, municipio=municipio,
            localidad=statistics.mode(l for _, _, l in puntos),
            aliases=unicos([bonito, f'Plaza {bonito}' if not mercado and not normal(bonito).startswith('plaza') else bonito]),
            keywords=unicos(['mercado' if mercado else 'plaza comercial', 'compras', municipio.lower()]),
            clase='Mercado' if mercado else 'Plaza comercial', muestras=len(puntos),
        ))
    salida.extend(_sin_repetir_instituciones(instituciones))

    # A pie desde alguna parada.
    utiles = []
    for c in salida:
        parada, d = cerca.mas_cercana(c.lat, c.lng)
        if parada is None or d > max_metros:
            descartes['lejos de toda parada'] += 1
            continue
        c.parada, c.metros_parada = f'{parada.nombre} ({parada.ruta})', d
        utiles.append(c)
    return utiles, dict(descartes)


def _sin_repetir_instituciones(items: list[Candidato]) -> list[Candidato]:
    """El DENUE repite turnos de una misma escuela (matutino, vespertino): una
    por nombre y lugar. Nombres iguales en otras colonias llevan la colonia."""
    por_nombre: dict[str, list[Candidato]] = defaultdict(list)
    for c in items:
        por_nombre[normal(c.nombre)].append(c)
    salida = []
    for grupo in por_nombre.values():
        elegidos: list[Candidato] = []
        for c in grupo:
            if any(metros(c.lat, c.lng, e.lat, e.lng) < 150 or
                   (c.clase.split('|', 1)[1] == e.clase.split('|', 1)[1] and
                    metros(c.lat, c.lng, e.lat, e.lng) < 1000) for e in elegidos):
                continue
            elegidos.append(c)
        repetido = len(elegidos) > 1
        for c in elegidos:
            colonia = c.clase.split('|', 1)[1]
            if repetido and colonia:
                c.nombre = f'{c.nombre} · {colonia}'
            c.clase = c.clase.split('|', 1)[0]
            salida.append(c)
    return salida


# ── cruce con lo editorial y salida ─────────────────────────────────────────

def cruzar(base: dict, nuevos: list[Candidato]) -> tuple[list[dict], list[str]]:
    existentes = base['features']
    nombres_base = []
    for f in existentes:
        p = f['properties']
        lng, lat = f['geometry']['coordinates']
        claves = {normal(p['nombre'])} | {normal(a) for a in (p.get('aliases') or '').split('|') if a}
        nombres_base.append((claves, lat, lng))
    ids = {f['properties']['id'] for f in existentes}
    agregados, omitidos = [], []
    vistos: list[tuple[str, float, float]] = []
    for c in sorted(nuevos, key=lambda c: (c.categoria, normal(c.nombre))):
        clave = normal(c.nombre)
        if any(clave in claves and metros(c.lat, c.lng, lat, lng) < 1500 for claves, lat, lng in nombres_base):
            omitidos.append(f'{c.nombre} (ya está en el catálogo editorial)')
            continue
        if any(clave == n and metros(c.lat, c.lng, a, b) < 400 for n, a, b in vistos):
            continue
        cid, n = c.id, 2
        while cid in ids:
            cid, n = f'{c.id}_{n}', n + 1
        ids.add(cid)
        vistos.append((clave, c.lat, c.lng))
        agregados.append({
            'type': 'Feature',
            'properties': {
                'id': cid,
                'nombre': c.nombre.replace('|', ' '),
                'nombreEN': None,
                'categoria': c.categoria,
                'aliases': '|'.join(unicos(c.aliases)),
                'keywords': '|'.join(unicos(c.keywords)),
                'municipio': c.municipio or None,
                'localidad': c.localidad or None,
                'fuente': FUENTE_DENUE,
                'activo': True,
                'notas': f'{c.clase}. Parada más cercana: {c.parada}, {round(c.metros_parada)} m.',
            },
            'geometry': {'type': 'Point', 'coordinates': [round(c.lng, 6), round(c.lat, 6)]},
        })
    return agregados, omitidos


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--denue', type=Path, nargs='+', required=True)
    ap.add_argument('--rutas', type=Path, default=Path('rutas'))
    ap.add_argument('--base', type=Path, default=Path('places/lugares.geojson'))
    ap.add_argument('--salida', type=Path, required=True)
    ap.add_argument('--reporte', type=Path)
    ap.add_argument('--max-metros', type=float, default=MAX_METROS_PARADA)
    a = ap.parse_args(argv)

    paradas = leer_paradas(a.rutas)
    filas = (f for ruta in a.denue for f in leer_denue(ruta))
    nuevos, descartes = armar(filas, paradas, max_metros=a.max_metros)
    base = json.loads(a.base.read_text(encoding='utf-8'))
    agregados, omitidos = cruzar(base, nuevos)

    salida = dict(base)
    salida['features'] = list(base['features']) + agregados
    texto = json.dumps(salida, ensure_ascii=False, separators=(',', ':'))
    while len(texto.encode('utf-8')) > MAX_BYTES and agregados:
        # Primero se sueltan las instituciones más lejanas de una parada.
        agregados.sort(key=lambda f: (f['properties']['categoria'] != 'institucion',
                                      -float(re.search(r'(\d+) m\.$', f['properties']['notas']).group(1))))
        agregados.pop(0)
        salida['features'] = list(base['features']) + agregados
        texto = json.dumps(salida, ensure_ascii=False, separators=(',', ':'))
    a.salida.write_text(texto + '\n', encoding='utf-8')

    por_cat = defaultdict(int)
    for f in agregados:
        por_cat[f['properties']['categoria']] += 1
    resumen = [
        f'# Lugares del DENUE para el buscador',
        '',
        f'- Editoriales que se conservan: {len(base["features"])}',
        f'- Nuevos: {len(agregados)} ' + ', '.join(f'{k} {v}' for k, v in sorted(por_cat.items())),
        f'- Paradas usadas para el cruce: {len(paradas)} (máximo {a.max_metros:.0f} m a pie)',
        f'- Tamaño: {len(texto.encode("utf-8")):,} bytes',
        '',
        '## Descartes',
        *[f'- {k}: {v}' for k, v in sorted(descartes.items())],
        '',
        f'## Ya estaban en el catálogo editorial ({len(omitidos)})',
        *[f'- {o}' for o in omitidos[:80]],
        '',
        '## Nuevos (nombre · categoría · parada más cercana)',
        *[f'- {f["properties"]["nombre"]} · {f["properties"]["categoria"]} · {f["properties"]["notas"]}'
          for f in agregados],
    ]
    if a.reporte:
        a.reporte.write_text('\n'.join(resumen) + '\n', encoding='utf-8')
    print('\n'.join(resumen[:8]))
    return 0


if __name__ == '__main__':
    sys.exit(main())
