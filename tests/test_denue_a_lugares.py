"""Pruebas del armado de lugares desde el DENUE (datos sintéticos)."""
import csv
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts' / 'places'))
import denue_a_lugares as dl  # noqa: E402

CAMPOS = ['id', 'nom_estab', 'raz_social', 'codigo_act', 'nombre_act', 'tipo_asent', 'nomb_asent',
          'tipocencom', 'nom_cencom', 'municipio', 'localidad', 'latitud', 'longitud', 'telefono']
CONTRATO = {'id', 'nombre', 'nombreEN', 'categoria', 'aliases', 'keywords', 'municipio',
            'localidad', 'fuente', 'activo', 'notas'}


def fila(**kw):
    base = {k: '' for k in CAMPOS}
    base.update(municipio='OAXACA DE JUÁREZ', localidad='OAXACA DE JUÁREZ', telefono='9510000000')
    base.update(kw)
    return base


def csv_de(filas):
    s = io.StringIO()
    w = csv.DictWriter(s, fieldnames=CAMPOS)
    w.writeheader()
    w.writerows(filas)
    return s.getvalue().encode('latin-1')


class Prueba(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / 'rutas').mkdir()
        (self.dir / 'rutas' / 'RT01.json').write_text(json.dumps({
            'id': 'RT01', 'paradas': [
                {'id': 'RT01_IDA_01', 'nombre': 'SAN FELIPE', 'lat': 17.0960, 'lng': -96.7110},
                {'id': 'RT01_IDA_02', 'nombre': 'ZOCALO', 'lat': 17.0610, 'lng': -96.7255},
            ]}), encoding='utf-8')
        (self.dir / 'base.geojson').write_text(json.dumps({
            'type': 'FeatureCollection', 'name': 'lugares_v1', 'features': [{
                'type': 'Feature', 'properties': {
                    'id': 'PL_ZOCALO_OAXACA', 'nombre': 'Zócalo', 'nombreEN': None,
                    'categoria': 'zonaUrbana', 'aliases': 'Zócalo|Centro de Oaxaca', 'keywords': 'centro',
                    'municipio': 'Oaxaca de Juárez', 'localidad': 'Oaxaca de Juárez',
                    'fuente': 'YUUBUS', 'activo': True, 'notas': None},
                'geometry': {'type': 'Point', 'coordinates': [-96.7255, 17.0610]}}]}), encoding='utf-8')
        filas = []
        # San Felipe del Agua: 5 negocios juntos.
        for i in range(5):
            filas.append(fila(nom_estab=f'TIENDA {i}', codigo_act='461110', tipo_asent='PUEBLO',
                              nomb_asent='SAN FELIPE DEL AGUA', latitud=f'{17.0955 + i * 0.0002}',
                              longitud='-96.7105'))
        # Colonia con sólo 2 negocios: no alcanza.
        for i in range(2):
            filas.append(fila(nom_estab='X', codigo_act='461110', tipo_asent='COLONIA',
                              nomb_asent='LA ESCONDIDA', latitud='17.0700', longitud='-96.7200'))
        # Colonia dispersa: negocios a kilómetros.
        for lat in ('17.0600', '17.0900', '17.1200'):
            filas.append(fila(nom_estab='X', codigo_act='461110', tipo_asent='COLONIA',
                              nomb_asent='REVUELTA', latitud=lat, longitud='-96.7200'))
        # Centro (ya editorial como Zócalo/Centro de Oaxaca): no se duplica.
        for i in range(4):
            filas.append(fila(nom_estab='X', codigo_act='461110', tipo_asent='COLONIA',
                              nomb_asent='CENTRO DE OAXACA', latitud=f'{17.0612 + i * 0.0001}',
                              longitud='-96.7256'))
        # Escuela con dos turnos en el mismo lugar: una sola.
        for turno in ('MATUTINO', 'VESPERTINO'):
            filas.append(fila(nom_estab='SECUNDARIA TECNICA 1', codigo_act='611141',
                              tipo_asent='PUEBLO', nomb_asent='SAN FELIPE DEL AGUA',
                              latitud='17.0958', longitud='-96.7108', nombre_act=turno))
        # Hospital lejos de toda parada: fuera.
        filas.append(fila(nom_estab='HOSPITAL LEJANO', codigo_act='622112', latitud='17.0100',
                          longitud='-96.6000'))
        # Plaza comercial con 3 locales.
        for i in range(3):
            filas.append(fila(nom_estab=f'LOCAL {i}', codigo_act='463211', tipocencom='PLAZA COMERCIAL',
                              nom_cencom='PLAZA DEL VALLE', latitud=f'{17.0615 + i * 0.0001}',
                              longitud='-96.7250'))
        (self.dir / 'denue.csv').write_bytes(csv_de(filas))

    def correr(self):
        salida = self.dir / 'salida.geojson'
        dl.main(['--denue', str(self.dir / 'denue.csv'), '--rutas', str(self.dir / 'rutas'),
                 '--base', str(self.dir / 'base.geojson'), '--salida', str(salida),
                 '--reporte', str(self.dir / 'reporte.md')])
        return json.loads(salida.read_text(encoding='utf-8'))

    def test_arma_lugares_utiles_y_respeta_lo_editorial(self):
        d = self.correr()
        nombres = [f['properties']['nombre'] for f in d['features']]
        self.assertEqual(nombres[0], 'Zócalo')
        self.assertIn('San Felipe del Agua', nombres)
        self.assertIn('Secundaria Técnica 1', nombres)
        self.assertEqual(nombres.count('Secundaria Técnica 1'), 1)
        self.assertIn('Plaza del Valle', nombres)
        self.assertNotIn('La Escondida', nombres)
        self.assertNotIn('Revuelta', nombres)
        self.assertNotIn('Centro de Oaxaca', nombres)
        self.assertNotIn('Hospital Lejano', nombres)
        san_felipe = next(f for f in d['features'] if f['properties']['nombre'] == 'San Felipe del Agua')
        self.assertEqual(san_felipe['properties']['categoria'], 'pueblo')
        self.assertIn('Pueblo San Felipe del Agua', san_felipe['properties']['aliases'].split('|'))
        self.assertEqual(san_felipe['properties']['fuente'], 'INEGI DENUE 11/2026')

    def test_cumple_el_contrato_places_v1_y_no_guarda_datos_de_contacto(self):
        d = self.correr()
        texto = json.dumps(d, ensure_ascii=False)
        self.assertNotIn('9510000000', texto)
        ids = set()
        for f in d['features']:
            p = f['properties']
            self.assertEqual(set(p), CONTRATO)
            self.assertRegex(p['id'], r'^PL_[A-Z0-9]+(?:_[A-Z0-9]+)*$')
            self.assertLessEqual(len(p['id']), 128)
            self.assertNotIn(p['id'], ids)
            ids.add(p['id'])
            self.assertIn(p['categoria'], {'zonaUrbana', 'pueblo', 'mercado', 'institucion', 'cultura', 'eventoFijo'})
            for clave in ('aliases', 'keywords'):
                items = [i.strip() for i in p[clave].split('|')] if p[clave].strip() else []
                self.assertEqual(len(items), len(set(items)), p)
                self.assertTrue(all(items) and len(items) <= 64)
            lng, lat = f['geometry']['coordinates']
            self.assertTrue(-180 <= lng <= 180 and -90 <= lat <= 90)

    def test_titulo(self):
        self.assertEqual(dl.titulo('SAN FELIPE DEL AGUA'), 'San Felipe del Agua')
        self.assertEqual(dl.titulo('UNIDAD HABITACIONAL IMSS II'), 'Unidad Habitacional IMSS II')
        self.assertEqual(dl.titulo('5 SEÑORES'), '5 Señores')


if __name__ == '__main__':
    unittest.main()
