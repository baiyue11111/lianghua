"""The missing set is a difference, not a watermark.

Every case here is something a ``max(date)`` per security cannot express: a
hole in the middle of a series, a session before a security listed, a session
after it delisted, and a row that exists but carries no value for a field the
caller asked for.
"""
import json
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from market import build_data

from collect.core import Collect
from collect.methods import Methods
from collect.sources import Sources
from protocol import Filter, TableQuery

SESSIONS = ['2025-01-02', '2025-01-03', '2025-01-06', '2025-01-07', '2025-01-08']


def bar(code, day, close=10.0):
    return {'code': code, 'date': day, 'open': close, 'high': close, 'low': close,
            'close': close, 'volume': 100.0, 'amount': 1000.0,
            'close_hfq': close, 'amount_hfq': 1000.0}


class MissingDaysTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.data = build_data(Path(self._tmp.name))
        self.methods = Methods(self.data)
        self.data.put_rows(
            'fx_bars',
            [bar('sh.600000', '2025-01-02'), bar('sh.600000', '2025-01-06'),
             {**bar('sh.600000', '2025-01-07'), 'close': None},
             *[bar('sh.600001', day) for day in SESSIONS]],
            keys=('code', 'date'),
            types={'code': 'VARCHAR', 'date': 'VARCHAR', 'open': 'DOUBLE', 'high': 'DOUBLE',
                   'low': 'DOUBLE', 'close': 'DOUBLE', 'volume': 'DOUBLE', 'amount': 'DOUBLE',
                   'close_hfq': 'DOUBLE', 'amount_hfq': 'DOUBLE'},
            storage='parquet')
        self.data.bind('fx', 'bars', 'lake:fx_bars')
        self.data.save_calendar('fx', {'sessions': SESSIONS,
                                       'coverage': [{'start': SESSIONS[0], 'end': SESSIONS[-1]}]})
        self.data.save_manifest('fx', {'schema': 3, 'calendar': 'calendar:fx',
                                       'inputs': {'bars': 'lake:fx_bars'}, 'fields': {},
                                       'scope': {'symbols': ['sh.600000', 'sh.600001',
                                                             'sz.000001', 'sz.000002'],
                                                 'universe': 'TEST'}})
        for code, listed, delisted in (('sh.600000', '2010-01-04', None),
                                       ('sh.600001', '2025-01-02', None),
                                       ('sz.000001', '2025-01-07', None),
                                       ('sz.000002', '2010-01-04', '2025-01-06')):
            self.data.save_fact({
                'schema': 1, 'kind': 'security', 'code': code,
                'start': None, 'end': None, 'year': None, 'source_hash': 'a' * 64,
                'records': [{'listing_date': listed, 'delisting_date': delisted,
                             'type': '1', 'status': '1' if delisted is None else '0'}]})
        self.source = {'id': 'daily', 'storage_id': 'fx', 'dataset_id': 'fx',
                       'method': 'sina_daily',
                       'fields': ['open', 'high', 'low', 'close', 'volume', 'amount']}

    def tearDown(self):
        self.data._store.close()
        self._tmp.cleanup()

    def missing(self, codes, **kwargs):
        return self.methods.missing_days(self.source, codes, **kwargs)

    def test_a_hole_in_the_middle_is_reported(self):
        self.assertEqual(self.missing(['sh.600000'], start=SESSIONS[0], end=SESSIONS[-1]),
                         {'sh.600000': ['2025-01-03', '2025-01-07', '2025-01-08']})

    def test_a_row_without_a_requested_value_counts_as_absent(self):
        # 2025-01-07 exists for sh.600000 but carries no close.
        self.assertIn('2025-01-07',
                      self.missing(['sh.600000'], start=SESSIONS[0], end=SESSIONS[-1])['sh.600000'])

    def test_a_complete_series_is_left_out_of_the_answer(self):
        self.assertEqual(self.missing(['sh.600001'], start=SESSIONS[0], end=SESSIONS[-1]), {})

    def test_sessions_before_listing_are_not_missing(self):
        self.assertEqual(self.missing(['sz.000001'], start=SESSIONS[0], end=SESSIONS[-1]),
                         {'sz.000001': ['2025-01-07', '2025-01-08']})

    def test_sessions_after_delisting_are_not_missing(self):
        self.assertEqual(self.missing(['sz.000002'], start=SESSIONS[0], end=SESSIONS[-1]),
                         {'sz.000002': ['2025-01-02', '2025-01-03']})

    def test_resume_finds_old_holes_inside_the_stored_series(self):
        self.assertEqual(self.missing(['sh.600000'], end=SESSIONS[-1]),
                         {'sh.600000': ['2025-01-03', '2025-01-07', '2025-01-08']})

    def test_restart_reconciles_old_and_new_gaps_and_retries_empty_results(self):
        sources = Sources(self.data)
        source = sources.register({**self.source, 'name': 'Daily fixture', 'method': 'fixture',
                                   'data_type': 'daily', 'frequency': 'daily', 'defaults': {},
                                   'fields': ['volume']})
        self.data.save_calendar('fx', {'sessions': [*SESSIONS, '2025-01-09'],
                                       'coverage': [{'start': SESSIONS[0], 'end': '2025-01-09'}]})
        self.data.delete(TableQuery('fx_bars', (Filter('code', 'eq', 'sh.600000'),
                                               Filter('date', 'eq', '2025-01-07'))))
        self.data.update_registry(lambda registry: {**registry, 'markets': [{
            'scope': 'TEST', 'timezone': 'Asia/Shanghai', 'session_close': '15:00',
            'calendar': 'calendar:fx', 'collect': {'default': ['prices'], 'data': {
                'prices': {'source': source['id'], 'codes': ['sh.600000', 'sh.600001']}}},
        }]})
        now = datetime(2025, 1, 8, 16, tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
        # This pre-existing plan had already advanced past the old hole. The
        # last two trading sessions passed while the service was stopped.
        first = Collect(sources, self.methods)
        first._state('collection_schedules', 'market:TEST', {
            'kind': 'market', 'market': 'TEST', 'enabled': True, 'last_session': '2025-01-06',
            'next_at': now - 86400, 'delay_seconds': 1800,
        })
        first.close()
        collector = Collect(sources, self.methods)
        calls = []

        def fetch(_source, request):
            calls.append((request['codes'], request['start'], request['end']))
            rows = [] if len(calls) == 1 else [
                {'code': 'sh.600000', 'date': day, 'volume': 100.0}
                for day in ('2025-01-03', '2025-01-07', '2025-01-08')]
            return {'records': rows, 'raw': [], 'scope': {}}

        self.methods.handlers['fixture'] = fetch
        try:
            with patch('collect.core.time.time', return_value=now), patch.object(collector, '_loop'):
                collector.start()
            collector.tick(now)
            state = collector.handle('collection.automatic', {'market': 'TEST'})
            self.assertEqual(state['last_outcome'], 'partial')
            self.assertEqual(state['targets'][0]['coverage_pending'], 3)
            self.assertIn('expected daily bars are still missing', state['schedule_error'])
            # A count without a scope is not evidence: the same three days
            # over a week is a defect, over a decade it is a suspension.
            self.assertIn('for 1 code in 2025-01-03..2025-01-08', state['schedule_error'])
            facts = {fact['label']: fact['value'] for fact in collector.console()[0]['facts']}
            self.assertEqual(facts.get('待补日线'), 3)
            collector.tick(state['next_run_at'])
            self.assertEqual(self.methods.pending_days(source, ['sh.600000'], end='2025-01-08'), {})
            state = collector.handle('collection.automatic', {'market': 'TEST'})
            self.assertEqual(state['last_outcome'], 'succeeded')
            self.assertEqual(state['targets'][0]['coverage_pending'], 0)
            event = collector.console()[0]['events'][0]
            self.assertEqual((event.get('market'), event.get('requested_end'), event.get('data_as_of')),
                             ('TEST', '2025-01-08', '2025-01-08'))
            audit = self.data.scan(TableQuery('collection_audit')).table.to_pylist()
            self.assertTrue(audit)
            # ``incoming`` is its own set of columns now (digests / previous /
            # page_index), so it must not linger inside the settings JSON.
            self.assertTrue(all('incoming' not in json.loads(row['settings']) for row in audit))
            self.assertTrue(all('page_index' in row for row in audit))
            self.assertEqual(calls, [(['sh.600000'], '2025-01-03', '2025-01-08')] * 2)
            self.assertEqual(self.data.table('lake:fx_bars').num_rows, 10)
        finally:
            collector.close()
        restored = Collect(sources, self.methods)
        try:
            with patch('collect.core.time.time', return_value=now + 600), patch.object(restored, '_loop'):
                restored.start()
            restored.tick(now + 600)
            self.assertEqual(len(calls), 2)
        finally:
            restored.close()

    def test_an_unknown_code_is_reported_for_every_session_it_could_trade(self):
        self.assertEqual(sorted(self.missing(['sz.000003'], start=SESSIONS[0],
                                             end=SESSIONS[-1])['sz.000003']), SESSIONS)

    def test_a_series_keyed_by_something_other_than_a_security_still_diffs(self):
        self.assertEqual(self.missing(['fred.nasdaqcom'], start=SESSIONS[0], end=SESSIONS[-1]),
                         {'fred.nasdaqcom': SESSIONS})

    def test_both_spellings_of_one_code_get_the_same_answer(self):
        self.assertEqual(
            self.missing(['sh.600000', '600000'], start=SESSIONS[0], end=SESSIONS[-1]),
            {'sh.600000': ['2025-01-03', '2025-01-07', '2025-01-08'],
             '600000': ['2025-01-03', '2025-01-07', '2025-01-08']})

    def test_without_a_calendar_there_is_no_difference_to_take(self):
        empty = build_data(Path(self._tmp.name) / 'bare')
        try:
            self.assertIsNone(Methods(empty).missing_days(self.source, ['sh.600000'], end=SESSIONS[-1]))
        finally:
            empty._store.close()

    def test_coverage_reads_the_same_difference(self):
        coverage = self.methods.daily_coverage(
            'fx', ('sh.600000',), start=date.fromisoformat(SESSIONS[0]),
            end=date.fromisoformat(SESSIONS[-1]), fields=('close',), identity='fx')
        self.assertEqual(coverage['missing'], {'sh.600000': ['2025-01-03', '2025-01-07', '2025-01-08']})
        self.assertFalse(coverage['complete'])
        self.assertEqual(coverage['sessions'], tuple(SESSIONS))

    def test_missing_days_ignores_nullable_valuation_fields_when_status_is_present(self):
        # Suspended / pre-revenue sessions legitimately have NULL turn/peTTM while tradestatus & isST are present.
        self.data.put_rows('fx_factors', [
            {'code': 'sh.600000', 'date': '2025-01-02', 'tradestatus': 0.0, 'isST': 0.0, 'turn': None, 'peTTM': None},
        ], keys=('code', 'date'), types={'tradestatus': 'DOUBLE', 'isST': 'DOUBLE', 'turn': 'DOUBLE', 'peTTM': 'DOUBLE'})
        self.data.bind('fx_factors', 'bars', 'lake:fx_factors')
        factor_source = {
            'id': 'daily_factors', 'storage_id': 'fx_factors', 'dataset_id': 'fx',
            'data_type': 'daily_factors', 'method': 'daily',
            'fields': ['tradestatus', 'isST', 'turn', 'peTTM'],
        }
        missing = self.methods.missing_days(factor_source, ['sh.600000'], start='2025-01-02', end='2025-01-03')
        self.assertEqual(missing, {'sh.600000': ['2025-01-03']})

    def test_pending_days_treats_suspended_bars_and_sidecar_tradestatus_zero_as_covered(self):
        # 1) Stored bar with tradestatus=0 and NULL volume/amount is an observed suspension, not a missing bar.
        self.data.put_rows('fx_bars', [
            {'code': 'sh.600000', 'date': '2025-01-03', 'open': 10.0, 'high': 10.0, 'low': 10.0,
             'close': 10.0, 'volume': None, 'amount': None, 'tradestatus': 0.0},
        ], keys=('code', 'date'), types={'tradestatus': 'DOUBLE', 'open': 'DOUBLE', 'high': 'DOUBLE',
                                         'low': 'DOUBLE', 'close': 'DOUBLE', 'volume': 'DOUBLE', 'amount': 'DOUBLE'})
        # 2) Sidecar fx_factors marking 2025-01-07 as tradestatus=0 excludes it from daily pending_days.
        self.data.put_rows('fx_factors', [
            {'code': 'sh.600000', 'date': '2025-01-07', 'tradestatus': 0.0, 'isST': 0.0},
        ], keys=('code', 'date'), types={'tradestatus': 'DOUBLE', 'isST': 'DOUBLE'})
        self.data.bind('fx_factors', 'bars', 'lake:fx_factors')
        daily_src = {**self.source, 'data_type': 'daily', 'fields': ['open', 'high', 'low', 'close', 'volume', 'amount']}
        pending = self.methods.pending_days(daily_src, ['sh.600000'], start='2025-01-02', end='2025-01-08')
        # 2025-01-03 (suspended bar in bars) and 2025-01-07 (suspended in fx_factors) are excluded; only 2025-01-08 remains.
        self.assertEqual(pending, {'sh.600000': ['2025-01-08']})


class LatestRequestTests(unittest.TestCase):
    """What ``latest`` asks the provider for, given a difference set."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.data = build_data(Path(self._tmp.name))
        self.fetched = []
        outer = self

        class Stub:
            data = self.data

            def fetch(self, source, request):
                outer.fetched.append((list(request['codes']), request['start'], request['end']))
                return {'records': [], 'raw': [], 'scope': {}, 'request': dict(request)}

            def validate(self, packet):
                pass

            def publish(self, source, packet):
                return {'ref': None, 'records': 0, 'failures': []}

            def records(self, source, offset=0, limit=0, *, include_audit=True):
                return {'snapshot_id': 'fixed'}

        self.collect = Collect(SimpleNamespace(get=lambda name: {'id': 'daily'}), Stub())

    def tearDown(self):
        self.data._store.close()
        self._tmp.cleanup()

    def test_a_security_with_nothing_absent_is_not_requested(self):
        job = self.collect._run({'id': 'daily'}, {'codes': ['sh.600000', 'sh.600001']},
                                missing={'sh.600000': ['2025-01-07', '2025-01-08']})
        self.assertEqual(self.fetched, [(['sh.600000'], '2025-01-07', '2025-01-08')])
        self.assertEqual(job['status'], 'finished')
        self.assertEqual(job['outcome'], 'succeeded')

    def test_the_request_covers_the_absent_span_only(self):
        self.collect._run({'id': 'daily'}, {'codes': ['sh.600000']},
                          missing={'sh.600000': ['2025-01-03', '2025-01-07']})
        self.assertEqual(self.fetched, [(['sh.600000'], '2025-01-03', '2025-01-07')])

    def test_sparse_gap_keeps_evidence_but_only_publishes_missing_dates(self):
        methods = self.collect.methods
        dates = ['2025-01-03', '2025-01-06', '2025-01-07']
        methods.fetch = lambda source, request: {
            'records': [{'date': day, 'raw_page': 0} for day in dates],
            'raw': ['page'], 'scope': {}, 'request': request}
        seen = []
        def publish(source, packet):
            seen.append((packet['records'], packet['raw']))
            return {'ref': None, 'records': len(packet['records']), 'failures': []}
        methods.publish = publish
        job = self.collect._run({'id': 'daily'}, {'codes': ['sh.600000']},
                                missing={'sh.600000': dates[::2]})
        self.assertEqual(job['records'], 2)
        self.assertEqual(seen, [([{'date': day, 'raw_page': 0} for day in dates[::2]], ['page'])])

    def test_an_empty_difference_makes_no_request_at_all(self):
        job = self.collect._run({'id': 'daily'}, {'codes': ['sh.600000']}, missing={})
        self.assertEqual(self.fetched, [])
        self.assertEqual(job['records'], 0)

    def test_batch_fetch_handler_groups_same_day_securities_into_one_request(self):
        self.collect.methods._code_key = lambda code: code
        job = self.collect._run(
            {'id': 'daily', 'method': 'sina_daily'},
            {'codes': ['sh.600000', 'sz.000001', 'sz.000002']},
            missing={'sh.600000': ['2026-12-07'], 'sz.000001': ['2026-12-07'], 'sz.000002': ['2026-12-04', '2026-12-07']},
        )
        self.assertEqual(self.fetched, [
            (['sh.600000', 'sz.000001'], '2026-12-07', '2026-12-07'),
            (['sz.000002'], '2026-12-04', '2026-12-07'),
        ])
        self.assertEqual(job['outcome'], 'succeeded')


if __name__ == '__main__':
    unittest.main()
