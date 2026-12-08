"""Tüm arşive erişim, arama, sayfalama ve yönetici gizlilik sınırları."""
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import main, monitor_auth, monitoring
from app.config import Settings


class QueryHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = monitor_auth.password_hash('history-test-password')

    def setUp(self):
        stack = self.enterContext(ExitStack())
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.config = Settings(_env_file=None, db_path=str(root / 'test.db'),
                               monitor_password_hash=self.password, monitor_session_secret='s' * 64,
                               monitor_public_url='https://testserver')
        for module in (main, monitoring, monitor_auth):
            stack.enter_context(patch.object(module, 'settings', self.config))
        monitor_auth._attempts.clear()
        self.client = stack.enter_context(TestClient(main.app, base_url='https://testserver'))

    def login(self):
        self.assertEqual(self.client.post('/monitor/login', json={
            'username': 'adminbakai', 'password': 'history-test-password'}).status_code, 200)

    def add(self, index, question='Soru', answer='Yanıt', ts='2025-01-01T00:00:00+00:00', ip=None):
        query_id = f'{index:032x}'
        with monitoring.connect() as conn:
            conn.execute('''INSERT INTO queries (id,ts,question,answer,client_ip,model,n_sources,
                total_ms,retrieval_ms,generation_ms,prompt,raw_answer,sources_json,history_json)
                VALUES (?,?,?,?,?,'approved-answer',0,100,20,80,'gizli prompt','ham yanıt','[]','[]')''',
                         (query_id, ts, question, answer, ip))
        return query_id

    def get(self, **params):
        response = self.client.get('/monitor/queries', params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_requires_login_and_disables_cache(self):
        self.add(1, question='Özel soru')
        response = self.client.get('/monitor/queries', params={'search': 'Özel'})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertNotIn('Özel soru', response.text)

    def test_every_old_record_is_reachable_without_duplicates_or_recent_limit(self):
        for index in range(63):
            self.add(index)
        self.login()
        ids = []
        for page in (1, 2, 3):
            data = self.get(page=page)
            self.assertEqual((data['total'], data['pages'], data['page']), (63, 3, page))
            self.assertLessEqual(len(data['items']), 25)
            ids.extend(row['id'] for row in data['items'])
        self.assertEqual(ids, [f'{index:032x}' for index in reversed(range(63))])
        self.assertEqual(self.get(page=999)['page'], 3)
        self.assertEqual(len(self.get(page_size=100)['items']), 63)

    def test_turkish_search_matches_questions_answers_and_ips_as_literal_text(self):
        target = self.add(1, question='ÖĞRENCİ İŞLERİ ve SINIF', answer='Burs %50_özel', ip='10.1.2.3')
        self.add(2, question='Diğer soru', answer='Burs 500 özel')
        self.login()
        for search in ('öğrenci işleri', 'sınıf', '%50_', '10.1.2.3'):
            with self.subTest(search=search):
                data = self.get(search=search)
                self.assertEqual([row['id'] for row in data['items']], [target])
        self.assertEqual(self.get(search="' OR 1=1 --")['total'], 0)
        self.assertEqual(self.get(search='   ')['total'], 2)

    def test_date_range_includes_whole_bishkek_days_at_both_utc_boundaries(self):
        dates = ['2026-12-02T17:59:59+00:00', '2026-12-02T18:00:00+00:00',
                 '2026-12-03T17:59:59.999999+00:00', '2026-12-03T18:00:00+00:00']
        for index, ts in enumerate(dates):
            self.add(index, ts=ts)
        self.login()
        data = self.get(start_date='2026-12-03', end_date='2026-12-03')
        self.assertEqual({row['id'] for row in data['items']}, {f'{i:032x}' for i in (1, 2)})
        self.assertEqual(self.get(start_date='2026-12-03')['total'], 3)
        self.assertEqual(self.get(end_date='2026-12-03')['total'], 3)

    def test_search_and_dates_share_the_same_filtered_total_and_pages(self):
        for index in range(30):
            self.add(index, question='Vize' if index % 2 else 'Burs', ts='2026-12-03T00:00:00+00:00')
        self.add(31, question='Vize')
        self.login()
        data = self.get(search='vize', start_date='2026-12-03', page_size=10, page=2)
        self.assertEqual((data['total'], data['pages'], len(data['items'])), (15, 2, 5))

    def test_hiding_details_also_prevents_search_inference(self):
        self.add(1, question='Özel soru', ip='10.1.2.3')
        self.config.monitor_show_query_details = False
        self.login()
        data = self.get()
        self.assertFalse(data['details_enabled'])
        for field in ('question', 'client_ip', 'feedback', 'answer', 'prompt', 'raw_answer', 'history_json'):
            self.assertNotIn(field, data['items'][0])
        self.assertEqual(self.client.get('/monitor/queries', params={'search': 'Özel'}).status_code, 403)

    def test_old_answer_detail_feedback_and_unknown_cost_are_preserved(self):
        query_id = self.add(1, answer='Eski tam yanıt')
        with monitoring.connect() as conn:
            conn.execute("INSERT INTO feedback(query_id,rating,reason,ts) VALUES (?,'down','outdated',?)",
                         (query_id, monitoring.utc_now()))
        self.login()
        row = self.get()['items'][0]
        self.assertIsNone(row['cost_usd'])
        self.assertEqual(row['feedback']['reason'], 'outdated')
        self.assertNotIn('prompt', row)
        self.assertNotIn('answer', row)
        response = self.client.get('/monitor/queries/' + query_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['answer'], 'Eski tam yanıt')

    def test_empty_archive_and_invalid_filters(self):
        self.login()
        data = self.get()
        self.assertEqual((data['total'], data['items'], data['pages'], data['page']), (0, [], 1, 1))
        for params in ({'page': 0}, {'page_size': 0}, {'page_size': 101}, {'search': 'x' * 201},
                       {'start_date': 'invalid'}, {'end_date': '2026-02-30'},
                       {'start_date': '2026-12-04', 'end_date': '2026-12-03'}, {'end_date': '9999-12-31'},
                       {'start_date': '0001-01-01'}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get('/monitor/queries', params=params).status_code, 422)


if __name__ == '__main__':
    unittest.main()
