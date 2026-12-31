"""Gallery is a management view, not proof that the stored bytes are intact."""
from contextlib import closing
import unittest
from unittest.mock import patch

import test_image_delivery as delivery
from angemedia_gateway import config as C
from angemedia_gateway.db import connection
from angemedia_gateway.reference_images import local_asset_to_data_url


class GalleryImageAvailabilityTest(unittest.TestCase):
    # Exercise the existing isolated, authenticated app and actual Local dispatcher.
    setUp = delivery.ImageDeliveryHttpTest.setUp
    dispatch = delivery.ImageDeliveryHttpTest.dispatch
    generate = delivery.ImageDeliveryHttpTest.generate

    def projected(self, row):
        detail = self.client.get('/v1/assets/' + row['id'])
        page = self.client.get('/v1/assets', params={'media_type': 'image'})
        self.assertEqual((detail.status_code, page.status_code), (200, 200))
        listed, = [a for a in page.json()['data'] if a['id'] == row['id']]
        self.assertEqual(detail.json()['data'], listed)
        self.assertNotIn('relative_path', listed)
        self.assertNotIn('storage_area', listed)
        return listed

    def history(self, job):
        page = self.client.get('/v1/history')
        self.assertEqual(page.status_code, 200)
        return next(h for h in page.json()['data'] if h['job_id'] == job['id'])

    def test_damaged_file_is_manageable_but_not_advertised(self):
        job, (row,) = self.generate('gallery fixture', delivery.png('blue'))
        path = C.OUTPUT_DIR / row['relative_path']
        original = path.read_bytes()
        self.assertEqual(self.projected(row)['url_path'], row['url_path'])
        self.assertEqual(self.history(job)['result_url'], row['url_path'])
        for contents in (b'', original[:-1], None):
            with self.subTest(contents=None if contents is None else len(contents)):
                if contents is None:
                    path.unlink()
                else:
                    path.write_bytes(contents)
                item = self.projected(row)
                self.assertIsNone(item['url_path'])
                self.assertEqual(item['delivery_status'], 'unavailable')
                self.assertIsNone(item['generation']['result_url'])
                self.assertEqual(item['job']['job_id'], job['id'])
                self.assertEqual(item['job']['status'], 'succeeded')  # Preserve historical fact.
                history = self.history(job)
                self.assertEqual((history['status'], history['result_url'], history['delivery_status']),
                                 ('completed', '', 'unavailable'))
                detail = self.client.get('/v1/jobs/' + job['id']).json()['data']
                self.assertEqual(detail['status'], 'succeeded')
                self.assertIsNone(detail['assets'][0]['url_path'])
                self.assertNotIn('url', detail['output_summary'])
        self.assertEqual(self.client.delete('/v1/assets/' + row['id']).status_code, 200)

    def test_gallery_does_not_open_bytes_or_query_each_scoped_image(self):
        for index in range(5):
            job, (row,) = self.generate('image ' + str(index), delivery.png('red'))
        with closing(connection.db_connect()) as conn:
            conn.execute('UPDATE assets SET job_id=NULL WHERE id=?', (row['id'],))
        with patch.object(connection, 'db_connect', wraps=connection.db_connect) as connects, \
             patch('angemedia_gateway.services.image_delivery.stream_digest', side_effect=AssertionError('bulk read')):
            page = self.client.get('/v1/assets', params={'media_type': 'image'})
        self.assertEqual(connects.call_count, 1)
        items = page.json()['data']
        self.assertEqual(len(items), 5)
        self.assertTrue(all(i['url_path'] for i in items))
        self.assertEqual(self.projected(row)['url_path'], row['url_path'])

        path = C.OUTPUT_DIR / row['relative_path']
        raw = path.read_bytes()
        path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 255]))
        # A listing is intentionally a cheap hint; use always checks the original content.
        self.assertEqual(self.projected(row)['url_path'], row['url_path'])
        url = '/v1/admin/media/generated/' + path.name
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertIn(self.client.get(url, params={'thumbnail': 'true'}).status_code, (400, 404))
        self.assertIsNone(local_asset_to_data_url(row['url_path']))
        path.unlink()
        self.assertEqual(self.projected(row)['delivery_status'], 'unavailable')
        self.assertEqual(self.history(job)['delivery_status'], 'unavailable')

    def test_legacy_unregistered_history_and_remote_results(self):
        # Versions before gallery rows existed could legitimately record local results.
        job, (row,) = self.generate('old history', delivery.png('green'))
        path = C.OUTPUT_DIR / 'historical.png'
        path.write_bytes(delivery.png('green'))
        for url in ('/generated/historical.png', 'https://provider.invalid/example.png'):
            with closing(connection.db_connect()) as conn:
                conn.execute('UPDATE generations SET result_url=? WHERE job_id=?', (url, job['id']))
            self.assertEqual(self.history(job)['result_url'], url)
        with closing(connection.db_connect()) as conn:
            conn.execute('UPDATE generations SET result_url=? WHERE job_id=?',
                         ('/generated/historical.png', job['id']))
        path.unlink()
        self.assertEqual(self.history(job)['delivery_status'], 'unavailable')
