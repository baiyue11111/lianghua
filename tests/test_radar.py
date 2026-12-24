"""Radar comparisons use independent sessions and actual observation times."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from market import build_data
from radar import Radar, turnover

NOW = datetime(2026, 11, 20, 2, 30, tzinfo=timezone.utc)
SESSIONS = ['2026-11-13', '2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19', '2026-11-20']


def quotes():
    return [{'code': 'sh.510999', 'data_at': day + 'T02:30:00+00:00',
             'price': 2, 'amount': 100, 'volume': 50} for day in SESSIONS[:-1]]


class RadarTests(unittest.TestCase):
    def score(self, rows, now=NOW):
        return turnover(rows, now, sessions=SESSIONS, timezone_name='Asia/Shanghai')

    def test_same_time_prior_sessions_detect_threefold_turnover(self):
        result = self.score([*quotes(), {'data_at': NOW.isoformat(), 'amount': 300}])
        self.assertEqual((result['status'], result['ratio'], result['baseline'], result['samples']),
                         ('surge', 3, 100, 5))

    def test_many_quotes_from_one_session_are_only_one_sample(self):
        rows = [{**quotes()[0], 'data_at': (NOW - timedelta(days=1, minutes=n)).isoformat()}
                for n in range(5)]
        result = self.score([*rows, {'data_at': NOW.isoformat(), 'amount': 300}])
        self.assertEqual((result['status'], result['samples'], result['ratio']),
                         ('insufficient', 1, None))

    def test_later_intraday_observations_and_other_times_are_excluded(self):
        rows = [{**row, 'data_at': (datetime.fromisoformat(row['data_at']) + timedelta(minutes=1)).isoformat()}
                for row in quotes()]
        result = self.score([*rows, {'data_at': NOW.isoformat(), 'amount': 300}])
        self.assertEqual((result['samples'], result['ratio']), (0, None))

    def test_weekends_and_samples_outside_session_window_are_excluded(self):
        rows = [*quotes(), {'data_at': '2026-11-15T02:30:00+00:00', 'amount': 1},
                {'data_at': NOW.isoformat(), 'amount': 300}]
        result = turnover(rows, NOW, sessions=SESSIONS, timezone_name='Asia/Shanghai',
                          window_days=3, min_samples=3)
        self.assertEqual((result['samples'], result['baseline']), (3, 100))

    def test_zero_baseline_missing_values_and_old_values_have_explicit_states(self):
        self.assertEqual(self.score([])['status'], 'unavailable')
        zero = [{**row, 'amount': 0} for row in quotes()]
        result = self.score([*zero, {'data_at': NOW.isoformat(), 'amount': 300}])
        self.assertEqual((result['status'], result['ratio']), ('insufficient', None))
        result = self.score([*quotes(), {'data_at': NOW.isoformat(), 'amount': 300}],
                            NOW + timedelta(minutes=10))
        self.assertEqual(result['status'], 'stale')

    def test_timezone_equivalence_and_invalid_observations(self):
        rows = [*quotes(), {'data_at': '2026-11-20T10:30:00+08:00', 'amount': 300}]
        self.assertEqual(self.score(rows)['ratio'], 3)
        for item in ({'data_at': '2026-11-20T10:30:00', 'amount': 100},
                     {'data_at': (NOW + timedelta(minutes=1)).isoformat(), 'amount': 100},
                     {'data_at': NOW.isoformat(), 'amount': float('nan')}):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.score([item])

    def test_module_reads_configured_standard_sources_and_queries_names(self):
        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            rule = {'id': 'turnover', 'source': 'snapshots', 'catalogue': 'securities',
                    'name_field': 'name', 'timezone': 'Asia/Shanghai', 'window_days': 20,
                    'min_samples': 5, 'threshold': 3, 'tolerance_seconds': 300,
                    'calendar': 'calendar:test'}
            data.update_registry(lambda _: {'sources': [
                {'id': 'snapshots'}, {'id': 'securities'},
                {'id': 'etf_catalogue', 'storage_id': 'securities'},
            ], 'radars': [rule, {'id': 'national_team', 'source': 'etf_daily',
                                  'codes': ['sh.510300'], 'min_ratio': 3}]})
            data.save_calendar('test', {'sessions': SESSIONS,
                'coverage': [{'start': SESSIONS[0], 'end': SESSIONS[-1]}]})
            data.put_rows('catalogue', [{'code': 'sh.510999', 'name': 'Example ETF'},
                                       {'code': 'sz.159888', 'name': 'Other fund'}], keys=('code',))
            data.bind('securities', 'records', 'lake:catalogue')
            history = quotes()
            history[0]['data_at'] = SESSIONS[0] + 'T02:27:00+00:00'
            history.append({**history[0], 'data_at': SESSIONS[0] + 'T02:29:00+00:00',
                            'amount': None})
            data.put_rows('observations', [*history, {'code': 'sh.510999',
                'data_at': NOW.isoformat(), 'price': 2, 'amount': 300, 'volume': 150}],
                keys=('code', 'data_at'))
            data.put_rows('observations', [
                {'code': 'sh.510999', 'data_at': (NOW + timedelta(minutes=1)).isoformat(),
                 'price': 2, 'amount': 999, 'volume': 150},
                {'code': 'sh.510999', 'data_at': '2026-11-15T01:00:00+00:00',
                 'price': 2, 'amount': 999, 'volume': 150},
            ], keys=('code', 'data_at'))
            data.bind('snapshots', 'records', 'lake:observations')
            radar = Radar(data)
            with patch('radar.datetime') as clock:
                clock.now.return_value = NOW
                clock.fromisoformat.side_effect = datetime.fromisoformat
                clock.combine.side_effect = datetime.combine
                radar.handle('radar.scan', {})
                result = radar.handle('radar.scan', {'q': 'EXAMPLE'})
            status = radar.console()[0]
            self.assertEqual(status['label'], '国家队雷达')
            # This fixture registers national_team but binds no daily bars, so
            # the radar has never scanned — warn, not a false "no signal" idle.
            self.assertEqual(status['level'], 'warn')
            self.assertEqual(len(result['items']), 1)
            self.assertEqual(result['items'][0]['ratio'], 3)
            with self.assertRaises(ValueError):
                Radar(data).handle('radar.scan', {'q': 3})

    def test_daily_flow_reports_fund_day_and_turnover_against_its_own_baseline(self):
        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            days = [f'2026-11-{day:02d}' for day in range(10, 21)]
            data.update_registry(lambda _: {'sources': [
                {'id': 'etf_daily', 'storage_id': 'daily_src'},
                {'id': 'etf_catalogue'},
            ], 'radars': []})
            data.put_rows('catalogue', [{'code': 'sh.510300', 'code_name': '沪深300ETF'}],
                          keys=('code',))
            data.bind('etf_catalogue', 'records', 'lake:catalogue')
            data.put_rows('daily_bars', [
                {'code': 'sh.510300', 'date': day,
                 'amount': 100_000_000 if day != days[-1] else 400_000_000}
                for day in days], keys=('code', 'date'))
            data.bind('daily_src', 'bars', 'lake:daily_bars')
            radar = Radar(data)
            flow = radar.handle('radar.flow', {'limit': 10, 'min_amount': 0})
            self.assertEqual(flow['available'], True)
            self.assertEqual(len(flow['items']), 1)
            item = flow['items'][0]
            self.assertEqual((item['date'], item['code'], item['name']),
                             (days[-1], 'sh.510300', '沪深300ETF'))
            self.assertEqual((item['amount'], item['baseline'], item['ratio']),
                             (400_000_000, 100_000_000, 4))
            console = radar.console()[0]
            self.assertEqual(console['label'], '国家队雷达')
            self.assertEqual(console['level'], 'ok')
            self.assertIn({'label': '信号日期', 'value': days[-1]}, console['facts'])

    def test_daily_flow_watchlist_excludes_non_core_funds(self):
        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            days = [f'2026-11-{day:02d}' for day in range(10, 21)]
            data.update_registry(lambda _: {'sources': [
                {'id': 'etf_daily', 'storage_id': 'daily_src'},
                {'id': 'etf_catalogue'},
            ], 'radars': [{'id': 'national_team', 'source': 'etf_daily',
                           'codes': ['sh.510300']}]})
            data.put_rows('catalogue', [
                {'code': 'sh.510300', 'code_name': '沪深300ETF'},
                {'code': 'sh.511060', 'code_name': '5年地方债ETF'},
            ], keys=('code',))
            data.bind('etf_catalogue', 'records', 'lake:catalogue')
            data.put_rows('daily_bars', [
                {'code': code, 'date': day,
                 'amount': 100_000_000 if day != days[-1] else 400_000_000}
                for code in ('sh.510300', 'sh.511060') for day in days
            ], keys=('code', 'date'))
            data.bind('daily_src', 'bars', 'lake:daily_bars')
            flow = Radar(data).handle('radar.flow', {'limit': 10, 'min_amount': 0})
            self.assertEqual([item['code'] for item in flow['items']], ['sh.510300'])

    def test_daily_flow_uses_breadth_not_single_fund_multiple(self):
        """A basket surging together is the signal; one thin fund spiking is noise.

        Mirrors 2026-11-27: every core fund's baseline was lifted by sustained
        buying, so real record turnover showed only 1.7x while a thin fund on a
        quiet day spiked 12x. Breadth separates the two without a ratio cutoff.
        """
        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            days = [f'2026-11-{day:02d}' for day in range(10, 21)]
            codes = ['sh.510300', 'sh.510050', 'sh.510500', 'sh.588000', 'sh.159915']
            data.update_registry(lambda _: {'sources': [
                {'id': 'etf_daily', 'storage_id': 'daily_src'},
                {'id': 'etf_catalogue'},
            ], 'radars': [{'id': 'national_team', 'source': 'etf_daily',
                           'codes': codes, 'min_ratio': 1.3,
                           'min_amount': 1_500_000_000, 'min_breadth': 3}]})
            data.put_rows('catalogue', [
                {'code': code, 'code_name': f'基金{code[-6:]}'} for code in codes],
                keys=('code',))
            data.bind('etf_catalogue', 'records', 'lake:catalogue')
            bars = []
            for code in codes:
                for day in days:
                    # Baseline already high from sustained buying (30亿), so a
                    # real basket surge to 45亿 is only 1.5x but large in absolute
                    # terms — exactly the 11-27 shape that a 3x rule missed.
                    amount = 3_000_000_000
                    if day == days[-1]:
                        amount = 4_500_000_000  # all five surge together
                    # 11-18: one fund spikes to 12亿 on a quiet day = 40x, but
                    # alone. A ratio rule fires here; breadth correctly ignores it.
                    if day == days[-3] and code == codes[-1]:
                        amount = 12_000_000_000
                    bars.append({'code': code, 'date': day, 'amount': amount})
            data.put_rows('daily_bars', bars, keys=('code', 'date'))
            data.bind('daily_src', 'bars', 'lake:daily_bars')
            radar = Radar(data)
            flow = radar.handle('radar.flow', {'limit': 50})
            # Only the synchronized day qualifies; the lone 12x spike is excluded.
            self.assertEqual(flow['as_of'], days[-1])
            self.assertEqual(len(flow['items']), 5)
            self.assertTrue(all(item['date'] == days[-1] for item in flow['items']))
            self.assertTrue(all(item['active_count'] == 5 for item in flow['items']))
            self.assertLess(max(item['ratio'] for item in flow['items']), 2)

    def test_flow_exposes_watermark_so_clear_is_not_confused_with_unscanned(self):
        """A quiet radar must say 'scanned through W, no signal', not look idle.

        The 2026-11-27 question — is that no national team, or has scanning not
        started? — is only answerable when the data watermark travels with the
        signal date. Three explicit states: signal / clear / unavailable.
        """
        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            days = [f'2026-11-{day:02d}' for day in range(24, 31)]
            data.update_registry(lambda _: {'sources': [
                {'id': 'etf_daily', 'storage_id': 'daily_src'},
                {'id': 'etf_catalogue'},
            ], 'radars': []})
            data.put_rows('catalogue', [{'code': 'sh.510300', 'code_name': '沪深300ETF'}],
                          keys=('code',))
            data.bind('etf_catalogue', 'records', 'lake:catalogue')
            data.put_rows('daily_bars', [
                {'code': 'sh.510300', 'date': day, 'amount': 100_000_000}
                for day in days], keys=('code', 'date'))
            data.bind('daily_src', 'bars', 'lake:daily_bars')
            radar = Radar(data)
            # No fund surges -> clear, but the watermark proves it was scanned.
            flow = radar.handle('radar.flow', {'min_amount': 0, 'min_ratio': 1.5})
            self.assertEqual(flow['state'], 'clear')
            self.assertEqual(flow['as_of'], None)
            self.assertEqual(flow['watermark'], days[-1])
            self.assertEqual(flow['items'], [])
            status = radar.console()[0]
            self.assertIn({'label': '数据水位', 'value': days[-1]}, status['facts'])
            self.assertEqual(status['level'], 'idle')
            self.assertIn(days[-1], status['summary'])

    def test_flow_watermark_advances_past_the_last_signal(self):
        """Signal on 11-27 with data through 11-30: watermark stays at 11-30."""
        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            days = [f'2026-11-{day:02d}' for day in range(10, 31)]
            data.update_registry(lambda _: {'sources': [
                {'id': 'etf_daily', 'storage_id': 'daily_src'},
                {'id': 'etf_catalogue'},
            ], 'radars': []})
            data.put_rows('catalogue', [{'code': 'sh.510300', 'code_name': '沪深300ETF'}],
                          keys=('code',))
            data.bind('etf_catalogue', 'records', 'lake:catalogue')
            data.put_rows('daily_bars', [
                {'code': 'sh.510300', 'date': day,
                 'amount': 400_000_000 if day == '2026-11-27' else 100_000_000}
                for day in days], keys=('code', 'date'))
            data.bind('daily_src', 'bars', 'lake:daily_bars')
            flow = Radar(data).handle('radar.flow', {'min_amount': 0, 'min_ratio': 2})
            self.assertEqual(flow['state'], 'signal')
            self.assertEqual(flow['as_of'], '2026-11-27')
            self.assertEqual(flow['watermark'], days[-1])  # 11-30, not 11-27
            self.assertGreater(flow['watermark'], flow['as_of'])

    def test_flow_without_data_reports_unavailable_not_clear(self):
        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            data.update_registry(lambda _: {'sources': [
                {'id': 'etf_daily', 'storage_id': 'daily_src'},
                {'id': 'etf_catalogue'},
            ], 'radars': []})
            data.put_rows('catalogue', [{'code': 'sh.510300', 'code_name': '沪深300ETF'}],
                          keys=('code',))
            data.bind('etf_catalogue', 'records', 'lake:catalogue')
            flow = Radar(data).handle('radar.flow', {})
            self.assertEqual(flow['state'], 'unavailable')
            self.assertEqual(flow['watermark'], None)
            self.assertEqual(flow['available'], False)
            self.assertEqual(Radar(data).console()[0]['level'], 'warn')

    def test_protocol_routes_radar_without_touching_market_or_collector(self):
        from backend import Modules, Protocol
        import importlib
        ui = importlib.import_module('frontend.ui-protocol')
        class Port:
            def __init__(self): self.calls = []
            def handle(self, operation, data):
                self.calls.append(operation)
                return {'items': []}
        ports = [Port() for _ in range(6)]
        protocol = Protocol(Modules(*ports))
        request = ui.UiRequest('radar-test', 'radar.scan',
                               'urn:lianghua:ui:input:radar.scan:v1', {})
        result = asyncio.run(protocol.send(request))
        self.assertNotEqual(result[0].kind, 'problem')
        self.assertEqual(ports[-1].calls, ['radar.scan'])
        self.assertTrue(all(not port.calls for port in ports[:-1]))


class RadarDailyVerdictTests(unittest.TestCase):
    """One verdict per day, with its evidence and trailing-year position."""

    def test_daily_timeline_marks_signal_day_with_reason_and_percentile(self):
        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            days = [f'2026-11-{day:02d}' for day in range(2, 21)]
            codes = ['sh.510300', 'sh.510050', 'sh.510500', 'sh.588000', 'sh.159915']
            data.update_registry(lambda _: {'sources': [
                {'id': 'etf_daily', 'storage_id': 'daily_src'},
                {'id': 'etf_catalogue'},
            ], 'radars': [{'id': 'national_team', 'source': 'etf_daily',
                           'codes': codes, 'min_breadth': 3}]})
            data.put_rows('catalogue', [{'code': code, 'code_name': f'基金{code[-6:]}'}
                                        for code in codes], keys=('code',))
            data.bind('etf_catalogue', 'records', 'lake:catalogue')
            rows = []
            for code in codes:
                for index, day in enumerate(days):
                    amount = 400_000_000 if index == len(days) - 1 else 100_000_000 + index
                    rows.append({'code': code, 'date': day, 'amount': amount})
            data.put_rows('daily_bars', rows, keys=('code', 'date'))
            data.bind('daily_src', 'bars', 'lake:daily_bars')
            verdict = Radar(data).handle('radar.daily', {'min_amount': 0})
            self.assertEqual(verdict['state'], 'signal')
            self.assertEqual(verdict['as_of'], days[-1])
            self.assertEqual(verdict['watermark'], days[-1])
            self.assertTrue(verdict['available'])
            timeline = verdict['days']
            self.assertEqual(timeline[0]['date'], days[-1])
            self.assertEqual(timeline[0]['verdict'], 'signal')
            self.assertEqual(timeline[0]['active_count'], len(codes))
            self.assertIn('同步放量', timeline[0]['reason'])
            self.assertIn('近一年', timeline[0]['reason'])
            self.assertEqual(len(timeline[0]['funds']), len(codes))
            top = timeline[0]['funds'][0]
            self.assertEqual(top['year_pct'], 1.0)  # record day tops its own history
            self.assertEqual(timeline[-1]['verdict'], 'clear')
            self.assertIn('未达', timeline[-1]['reason'])


class RadarVixTests(unittest.TestCase):
    """VIX is FRED context: one fetch, cached, scored without the catalog."""

    @staticmethod
    def _series(high=False):
        values = [14.0 + (i % 7) * 0.2 for i in range(260)]
        values[-1] = 38.0 if high else 13.5
        start = datetime.now(ZoneInfo('America/New_York')).date() - timedelta(days=len(values) - 1)
        return 'observation_date,VIXCLS\n' + ''.join(
            f'{(start + timedelta(days=i)).isoformat()},{value:.2f}\n'
            for i, value in enumerate(values))

    def _radar(self, csv):
        radar = Radar(None)
        self.addCleanup(radar.close)
        calls = []

        def transport(url, *, parser, **options):
            calls.append(url)
            return parser(csv)

        return radar, calls, transport

    def test_vix_scores_percentile_and_caches_for_the_day(self):
        radar, calls, transport = self._radar(self._series(high=True))
        with patch.object(radar.macro, '_http_get', side_effect=transport):
            first = radar._vix()
            second = radar._vix()
        self.assertEqual(len(calls), 1)  # one public fetch per process day
        self.assertTrue(first['available'])
        self.assertEqual(first['level'], 38.0)
        self.assertEqual(first['regime'], '高波动')
        self.assertEqual(first['state'], 'signal')
        self.assertGreaterEqual(first['pct'], 0.99)
        self.assertLessEqual(len(first['days']), 40)
        self.assertEqual(second, first)

    def test_vix_quiet_day_and_provider_failure(self):
        radar, _, transport = self._radar(self._series())
        with patch.object(radar.macro, '_http_get', side_effect=transport):
            quiet = radar._vix()
        self.assertEqual(quiet['regime'], '低波动')
        self.assertEqual(quiet['state'], 'clear')

        broken, _, _ = self._radar('')
        def fail(*args, **kwargs):
            raise OSError('offline')
        with patch.object(broken.macro, '_http_get', side_effect=fail):
            result = broken._vix()
        self.assertEqual(result['state'], 'unavailable')
        self.assertEqual(result['days'], [])

    def test_handle_routes_vix_and_rejects_inputs(self):
        radar = Radar.__new__(Radar)
        with patch.object(radar, '_vix', return_value={'state': 'clear'}) as mocked:
            self.assertEqual(radar.handle('radar.vix', {}), {'state': 'clear'})
            mocked.assert_called_once_with()
        with self.assertRaises(ValueError):
            radar.handle('radar.vix', {'q': 'x'})


class RadarIntradayTests(unittest.TestCase):
    """The session scan caches per day and decides on cross-section breadth."""

    def test_intraday_caches_per_day_and_gates_on_breadth(self):
        from collect import intraday

        calls = []

        class FakeBaostock:
            def __init__(self, config):
                pass

            def collect(self, request):
                calls.append(request['start'])
                records = []
                for code in request['codes']:
                    # First 5 funds burst mid-session, the rest are flat.
                    profile = [1.0] * 48
                    if code in request['codes'][:5]:
                        for i in range(6, 12):
                            profile[i] = 8.0
                    for i, amount in enumerate(profile):
                        records.append({'code': code, 'amount': amount,
                                        'time': f'2026112709{i:02d}000000'})
                return {'records': records, 'raw': []}

        radar = Radar.__new__(Radar)  # no catalog needed for this path
        radar._intraday_cache = {}
        with patch('collect.methods.BaostockDaily', FakeBaostock), \
             patch.object(intraday, 'WATCHLIST', tuple(f'f{i}' for i in range(12))):
            first = radar._intraday(day='2026-11-27')
            self.assertTrue(first['signal'])
            self.assertEqual(first['burst_count'], 5)
            self.assertEqual(first['state'], 'signal')
            # The chart needs the underlying line, not just the burst verdict.
            top = first['items'][0]
            self.assertEqual(len(top['series']), 48)
            self.assertTrue(all('at' in point and 'amount' in point and 'close' in point
                                for point in top['series']))
            self.assertEqual(top['window'][1] - top['window'][0], 3)
            second = radar._intraday(day='2026-11-27')
            self.assertEqual(len(calls), 1)  # cached: no second provider hit

    def test_intraday_rejects_bad_day(self):
        radar = Radar.__new__(Radar)
        radar._intraday_cache = {}
        for bad in ('not-a-date', 12345):
            with self.assertRaises(ValueError):
                radar._intraday(day=bad)

    def test_handle_routes_daily_and_rejects_extra_fields(self):
        radar = Radar.__new__(Radar)
        with patch.object(radar, '_daily', return_value={'days': []}) as mocked:
            self.assertEqual(radar.handle('radar.daily', {'days': 10}), {'days': []})
            mocked.assert_called_once_with(days=10, min_ratio=None,
                                           min_amount=None, min_breadth=None)
        with self.assertRaises(ValueError):
            radar.handle('radar.daily', {'q': 'x'})

    def test_handle_routes_intraday_and_rejects_extra_fields(self):
        radar = Radar.__new__(Radar)
        radar._intraday_cache = {}
        with patch.object(radar, '_intraday', return_value={'ok': True}) as mocked:
            self.assertEqual(radar.handle('radar.intraday', {'day': '2026-11-27'}),
                             {'ok': True})
            mocked.assert_called_once_with(day='2026-11-27', codes=None)
            radar.handle('radar.intraday', {'day': '2026-11-27', 'codes': ['f0']})
            mocked.assert_called_with(day='2026-11-27', codes=['f0'])
        with self.assertRaises(ValueError):
            radar.handle('radar.intraday', {'q': 'x'})

    def test_vix_failure_does_not_poison_day_cache(self):
        radar, calls, ok_transport = RadarVixTests._radar(self, RadarVixTests._series())
        with patch.object(radar.macro, '_http_get', side_effect=OSError('down')):
            failed = radar._vix()
        self.assertEqual(failed['state'], 'unavailable')
        # Simulate TTL expiry: must retry and recover on the same day.
        radar._vix_cache = (radar._vix_cache[0] - 120.0, radar._vix_cache[1])
        with patch.object(radar.macro, '_http_get', side_effect=ok_transport):
            recovered = radar._vix()
        self.assertEqual(recovered['state'], 'clear')
        self.assertEqual(len(calls), 1)

    def test_intraday_cache_isolates_codes_and_does_not_lock_unavailable(self):
        from collect import intraday

        calls = []

        class FakeBaostock:
            def __init__(self, config):
                pass

            def collect(self, request):
                calls.append(tuple(request['codes']))
                if len(calls) == 1:
                    return {'records': [], 'raw': []}  # mid-session / empty
                return {'records': [
                    {'code': c, 'amount': 1.0, 'time': f'2026112709{i:02d}000000'}
                    for c in request['codes'] for i in range(48)
                ], 'raw': []}

        radar = Radar.__new__(Radar)
        radar._intraday_cache = {}
        with patch('collect.methods.BaostockDaily', FakeBaostock), \
             patch.object(intraday, 'WATCHLIST', ('f0', 'f1')):
            first = radar._intraday(day='2026-11-27', codes=['f0'])
            self.assertEqual(first['state'], 'unavailable')
            # Expire short failure TTL and re-query with full basket: must not reuse partial/failed cache.
            for k, (exp, v) in list(radar._intraday_cache.items()):
                radar._intraday_cache[k] = (exp - 120.0, v)
            second = radar._intraday(day='2026-11-27', codes=['f0', 'f1'])
            self.assertEqual(second['state'], 'clear')
            self.assertEqual(second['scored_count'], 2)
            self.assertEqual(calls, [('f0',), ('f0', 'f1')])

    def test_batch_runs_independent_operations_concurrently(self):
        import time as _time

        radar = Radar.__new__(Radar)
        radar._pool = None
        with patch.object(radar, 'handle', side_effect=lambda op, val: (_time.sleep(0.05), (op, val))[1]):
            t0 = _time.perf_counter()
            out = radar.batch([('radar.flow', {}), ('radar.vix', {}), ('radar.scan', {}), ('radar.daily', {})])
            elapsed = _time.perf_counter() - t0
        self.assertEqual([op for op, _ in out], ['radar.flow', 'radar.vix', 'radar.scan', 'radar.daily'])
        self.assertLess(elapsed, 0.18)

    def test_quote_source_parks_outside_trading_hours(self):
        from collect.core import Collect
        from collect.methods import Methods
        from collect.sources import Sources

        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            data.save_calendar('cn_a', {'sessions': ['2026-12-09', '2026-12-10'],
                                        'coverage': [{'start': '2026-12-09', 'end': '2026-12-10'}]})
            data.update_registry(lambda _: {
                'sources': [{'id': 'etf_quotes', 'name': 'ETF Quotes', 'method': 'fixture',
                             'data_type': 'quotes', 'frequency': 'snapshot', 'defaults': {}}],
                'markets': [{'scope': 'CN_A', 'name': 'A股', 'calendar': 'calendar:cn_a',
                             'timezone': 'Asia/Shanghai', 'session_open': '09:30', 'session_close': '15:00'}],
                'radars': [{'id': 'turnover', 'source': 'etf_quotes', 'calendar': 'calendar:cn_a',
                            'timezone': 'Asia/Shanghai'}],
            })
            collect = Collect(Sources(data), Methods(data))
            try:
                calls = []
                collect.methods.handlers['fixture'] = lambda *_: (calls.append(1), {'records': [], 'raw': [], 'scope': {}})[1]
                after_close = datetime(2026, 12, 9, 20, 30, tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
                with patch('collect.core.time.time', return_value=after_close - 60):
                    sched = collect.schedule('etf_quotes', {'enabled': True, 'interval_seconds': 60})
                collect._tick_source(sched, after_close)
                self.assertEqual(calls, [])  # no provider hit after close
                parked = collect._state('collection_schedules', 'etf_quotes')
                expected_open = datetime(2026, 12, 10, 9, 20, tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
                self.assertEqual(parked['next_at'], expected_open)
            finally:
                collect.close()

    def test_vix_parses_cboe_csv_detects_lag_and_supports_force_refresh(self):
        from radar import _ny_vix_window, _parse_vix_csv

        cboe_csv = 'DATE,OPEN,HIGH,LOW,CLOSE\n12/07/2026,14.1,15.0,13.8,14.25\n12/08/2026,14.3,16.2,14.0,15.80\n'
        pts = _parse_vix_csv(cboe_csv)
        self.assertEqual(pts, [('2026-12-07', 14.25), ('2026-12-08', 15.80)])

        # 2026-12-09 21:12 +08:00 == 2026-12-09 08:12 EST -> expected settled session is 2026-12-08.
        now_utc = datetime(2026, 12, 9, 13, 12, tzinfo=timezone.utc)
        expected, next_settle = _ny_vix_window(now_utc)
        self.assertEqual(expected, '2026-12-08')
        self.assertGreater(next_settle, now_utc.timestamp())

        calls = []
        payloads = [
            'observation_date,VIXCLS\n2026-12-07,14.25\n',
            cboe_csv,
        ]

        def transport(url, *, parser, **options):
            calls.append(url)
            return parser(payloads[0 if len(calls) <= 2 else 1])

        radar = Radar(None)
        self.addCleanup(radar.close)
        with patch.object(radar.macro, '_http_get', side_effect=transport), \
             patch('radar.datetime') as clock:
            clock.now.return_value = now_utc
            clock.combine.side_effect = datetime.combine
            first = radar.handle('radar.vix', {})
            self.assertEqual(first['as_of'], '2026-12-07')
            self.assertEqual(first['expected_as_of'], '2026-12-08')
            self.assertTrue(first['lagging'])
            # Lagging result must NOT be locked until next US close; force=True refreshes immediately.
            refreshed = radar.handle('radar.vix', {'force': True})
            self.assertEqual(refreshed['as_of'], '2026-12-08')
            self.assertFalse(refreshed['lagging'])
            self.assertEqual(len(calls), 3)
            self.assertIn('VIXCLS', calls[1])

    def test_macro_board_unifies_stress_fed_polymarket_and_china_pulse(self):
        import json as _json
        from collect.macro import compute_net_liquidity, parse_polymarket_events, parse_yahoo_chart

        # 1. Exact FRED Net Liquidity unit conversion: WALCL & WTREGEN (Millions), RRP (Billions) -> Trillions
        nl = compute_net_liquidity([('2026-12-04', 7_000_000.0)], [('2026-12-04', 800_000.0)], [('2026-12-04', 200.0)])
        self.assertEqual(len(nl), 1)
        self.assertAlmostEqual(nl[0][1], 6.0, places=6)

        # 2. Yahoo ^MOVE chart JSON parser
        yahoo = {'chart': {'result': [{'timestamp': [1796601600, 1796688000],
                                       'indicators': {'quote': [{'close': [102.5, 118.4]}]}}]}}
        self.assertEqual(len(parse_yahoo_chart(yahoo)), 2)

        # 3. Polymarket macro filter & stringified outcomePrices parser
        poly = [
            {'title': 'Will the Fed cut rates in December?', 'slug': 'fed-dec', 'volume24hr': 500000,
             'markets': [{'question': 'Fed cuts 25bps in Dec?', 'outcomes': '["Yes","No"]',
                          'outcomePrices': '["0.72","0.28"]', 'oneDayPriceChange': 0.11, 'volume24hr': 500000}]},
            {'title': 'Who wins local sports match?', 'slug': 'sports', 'volume24hr': 999999,
             'markets': [{'question': 'Team A wins?', 'outcomes': '["Yes","No"]',
                          'outcomePrices': '["0.50","0.50"]', 'oneDayPriceChange': 0.20, 'volume24hr': 999999}]},
        ]
        ev = parse_polymarket_events(poly)
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]['prob'], 0.72)
        self.assertEqual(ev[0]['change_24h'], 0.11)

        # 4. End-to-end radar.board with local cn_a breadth + xinwenlianbo + mocked external feeds
        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            data.update_registry(lambda _: {'sources': [{'id': 'daily', 'storage_id': 'cn_a'}], 'radars': []})
            days = [f'2026-11-{d:02d}' for d in range(1, 26)]
            bars = [{'code': f'sh.60000{i}', 'date': day, 'close': 10.0 + idx * 0.1, 'amount': 1e8 * (i + 1)}
                    for i in range(5) for idx, day in enumerate(days)]
            data.put_rows('cn_a_bars', bars, keys=('code', 'date'))
            data.bind('cn_a', 'bars', 'lake:cn_a_bars')
            news_dir = Path(folder) / 'data' / 'source' / 'xinwenlianbo'
            news_dir.mkdir(parents=True, exist_ok=True)
            (news_dir / 'records.json').write_text(_json.dumps({'records': [{
                'date': '2026-12-08', 'url': 'https://cn.govopendata.com/xinwenlianbo/20261208/',
                'articles': [{'seq': 1, 'headline': '大力发展新质生产力与人工智能', 'content': '推进科技创新与扩大内需'}],
            }]}), encoding='utf-8')
            radar = Radar(data)
            try:
                def fake_http(url, *, parser, **options):
                    if 'polymarket' in url:
                        return parser(poly)
                    if 'yahoo' in url:
                        return parser(yahoo)
                    if 'xinwenlianbo' in url:
                        html = ('<article class="content-section"><h2>央行实施适度宽松货币政策</h2>'
                                '<div class="content-body"><p>保持流动性充裕，促进资本市场稳定发展。</p></div></article>'
                                '<article class="content-section"><h2>全国秋粮收购进展顺利</h2>'
                                '<div class="content-body"><p>各地稳步推进粮食收储工作。</p></div></article>')
                        return parser(html)
                    return parser('observation_date,VIXCLS\n2026-12-07,18.0\n2026-12-08,21.5\n')
                with patch.object(radar.macro, '_http_get', side_effect=fake_http):
                    board = radar.handle('radar.board', {})
                self.assertEqual(board['ids'], ['global_stress', 'fed_liquidity', 'polymarket', 'china_pulse'])
                by_id = {c['id']: c for c in board['cards']}
                self.assertEqual(len(by_id['global_stress']['metrics']), 3)
                self.assertEqual(len(by_id['fed_liquidity']['metrics']), 5)
                self.assertEqual(by_id['polymarket']['state'], 'signal')
                self.assertTrue(by_id['china_pulse']['metrics'][0]['available'])
                self.assertGreaterEqual(len(by_id['china_pulse']['events']), 2)
                single = radar.handle('radar.board', {'id': 'polymarket'})
                self.assertEqual(len(single['cards']), 1)
                with self.assertRaises(ValueError):
                    radar.handle('radar.board', {'id': 'unknown'})
            finally:
                radar.close()


class FedRadarTests(unittest.TestCase):
    def test_fred_uses_collection_transport_and_only_validates_the_same_url(self):
        from collect.methods import DEFAULT_TIMEOUT, session
        from collect.macro import MacroRadar
        from requests import Response

        radar = MacroRadar(None)
        csv = Response()
        csv.status_code = 200
        csv._content = b'observation_date,NFCI\n2026-12-04,-0.422\n'
        csv.headers['Last-Modified'] = 'Wed, 09 Dec 2026 15:58:28 GMT'
        unchanged = Response()
        unchanged.status_code = 304
        with patch.object(session(), 'get', side_effect=[csv, unchanged, csv]) as get:
            for day in (11, 11, 12):
                points = radar._fred_series('NFCI', datetime(2026, 12, day).date())
                self.assertEqual(points, [('2026-12-04', -0.422)])
        self.assertEqual([call.kwargs for call in get.call_args_list], [
            {'headers': headers, 'timeout': DEFAULT_TIMEOUT} for headers in (
                {}, {'If-Modified-Since': csv.headers['Last-Modified']}, {})])
        self.assertEqual(len(radar._http_cache), 1)

    def test_one_feed_down_preserves_other_metrics_and_retries(self):
        from collect.macro import MacroRadar, _FAIL_TTL
        from urllib.parse import parse_qs, urlsplit

        radar = MacroRadar(None)
        def fetch(url, *, parser, **options):
            qs = parse_qs(urlsplit(url).query)
            series = (qs.get('id') or qs.get('series_id'))[0]
            if series == 'WALCL':
                raise TimeoutError('offline')
            return parser(f'observation_date,{series}\n2026-12-11,1\n')

        with patch.object(radar, '_http_get', side_effect=fetch), self.assertLogs('collect.macro'):
            expiry, card = radar._fed_liquidity(NOW)
        self.assertEqual([m['available'] for m in card['metrics']], [False, True, True, True, True])
        self.assertEqual(expiry, NOW.timestamp() + _FAIL_TTL)

    def test_overlapping_force_refreshes_share_one_result(self):
        from collect.macro import MacroRadar
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier, Lock

        radar = MacroRadar(None)
        gate, lock = Barrier(4), Lock()

        # All readers must see the same cache generation before one starts its download.
        class Gate:
            def __enter__(self):
                gate.wait(timeout=3)
                lock.acquire()

            def __exit__(self, *exc):
                lock.release()

        radar._locks['fed_liquidity'] = Gate()
        with patch.object(radar, '_fed_liquidity', return_value=(0, {})) as build, ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: radar.card('fed_liquidity', force=True), range(4)))
        build.assert_called_once()
        self.assertTrue(all(result is results[0] for result in results))


class NationalTeamDirectionAndBarTests(unittest.TestCase):
    """Waveform (impulse rescue vs rectangular TWAP exit), SSE shares, and turnover bar metadata."""

    def test_waveform_and_fusion_separate_down_day_rescue_entry_from_rectangular_exit(self):
        from collect.intraday import analyse, compute_waveform_regimes, score_national_team

        # 1. Down-day panic rescue spike: market falls -2.3%, sharp volume impulse + afternoon burst + SSE creation.
        #    MUST be classified as ENTRY (buying support), NEVER exit!
        spike_series = [100e8] * 55 + [105e8, 95e8, 110e8, 90e8, 360e8]
        wf_spike = compute_waveform_regimes(spike_series)
        self.assertEqual(wf_spike[-1]['waveform'], 'impulse')
        self.assertGreater(wf_spike[-1]['impulse_score'], 0.6)

        amounts = [1e8] * 48
        opens, closes, vols = [], [], []
        p = 4.00
        for i in range(48):
            if 38 <= i < 42:
                amounts[i] = 15e8
                o, c = p, p * 0.999  # even slightly down during panic absorption
            else:
                o, c = p, p * 0.9994
            opens.append(o); closes.append(c); vols.append(amounts[i] / c)
            p = c
        intra_r = analyse(amounts, opens=opens, closes=closes, volumes=vols)
        self.assertTrue(intra_r['burst'])
        self.assertTrue(intra_r['afternoon_burst'])
        self.assertIsNotNone(intra_r['vwap'][-1])

        rescue_daily = {
            'active_count': 6, 'scored': 12, 'total_all_amount': 890e8, 'baseline_all_amount': 500e8,
            'basket_return': -0.0228, 'waveform_info': wf_spike[-1],
            'funds': [{'amount': 150e8, 'baseline': 60e8, 'ratio': 2.5, 'year_pct': 0.96,
                       'active': True, 'ret_20d': -0.05}] * 6,
        }
        rescue_intra = {
            'burst_count': 6, 'scored_count': 12, 'min_breadth': 5, 'signal': True,
            'items': [{'amount': 100e8, 'residual_share': 0.26, 'afternoon_burst': True, 'window': [38, 41]}] * 6,
        }
        rescue_shares = {'delta_1d_yi': 72.2, 'delta_5d_yi': 95.0, 'est_rmb_1d_yi': 260.0}
        # Even WITHOUT SSE shares (down-day spike + afternoon burst alone) -> ENTRY, not exit!
        j_rescue_no_share = score_national_team(rescue_daily, rescue_intra, min_breadth=5)
        self.assertEqual(j_rescue_no_share['direction'], 'entry')
        self.assertGreaterEqual(j_rescue_no_share['entry_confidence'], 70)
        self.assertLessEqual(j_rescue_no_share['exit_confidence'], 15)
        # WITH official SSE share creation (+72.2 亿份) -> very high confidence ENTRY!
        j_rescue = score_national_team(rescue_daily, rescue_intra, rescue_shares, min_breadth=5)
        self.assertEqual(j_rescue['direction'], 'entry')
        self.assertEqual(j_rescue['entry_confidence'] + j_rescue['exit_confidence'] + j_rescue['neutral_confidence'], 100)
        self.assertGreaterEqual(j_rescue['entry_confidence'], 85)
        self.assertIn('进场', j_rescue['verdict_label'])

        # 2. Multi-week rectangular TWAP exit plateau: 12 consecutive flat elevated days (1.9x-2.3x, CV < 0.15)
        #    on an elevated market, uniform intraday (no panic spike) + steady SSE share shrinkage.
        plateau_series = [100e8] * 55 + [210e8, 225e8, 195e8, 205e8, 215e8, 200e8, 220e8, 210e8, 205e8, 218e8, 208e8, 212e8]
        wf_plat = compute_waveform_regimes(plateau_series)
        self.assertEqual(wf_plat[-1]['waveform'], 'plateau')
        self.assertLess(wf_plat[-1]['cv_10d'], 0.15)
        self.assertGreaterEqual(wf_plat[-1]['plateau_days'], 10)
        self.assertGreater(wf_plat[-1]['plateau_score'], 0.7)

        exit_daily = {
            'active_count': 2, 'scored': 12, 'total_all_amount': 212e8, 'baseline_all_amount': 205e8,
            'basket_return': 0.004, 'waveform_info': wf_plat[-1],
            'funds': [{'amount': 35e8, 'baseline': 33e8, 'ratio': 1.06, 'year_pct': 0.78,
                       'active': False, 'ret_20d': 0.08}] * 12,
        }
        exit_intra = {'burst_count': 1, 'scored_count': 12, 'min_breadth': 5, 'signal': False, 'items': []}
        # Offline (pure rectangular plateau + uniform intraday, no shares) -> EXIT!
        j_exit_no_share = score_national_team(exit_daily, exit_intra, min_breadth=5)
        self.assertEqual(j_exit_no_share['direction'], 'exit')
        self.assertGreaterEqual(j_exit_no_share['exit_confidence'], 60)
        self.assertGreater(j_exit_no_share['exit_confidence'], j_exit_no_share['entry_confidence'] + 35)
        # With SSE share redemption (-65 亿份 over 5d) -> high-confidence EXIT!
        j_exit = score_national_team(exit_daily, exit_intra, {'delta_1d_yi': -22.0, 'delta_5d_yi': -85.0}, min_breadth=5)
        self.assertEqual(j_exit['direction'], 'exit')
        self.assertEqual(j_exit['entry_confidence'] + j_exit['exit_confidence'] + j_exit['neutral_confidence'], 100)
        self.assertGreaterEqual(j_exit['exit_confidence'], 80)
        self.assertIn('离场', j_exit['verdict_label'])

        # 3. Quiet day -> neutral / 观望 >= 85%
        quiet_wf = compute_waveform_regimes([100e8] * 60)[-1]
        quiet = score_national_team(
            {'active_count': 0, 'scored': 12, 'total_all_amount': 100e8, 'baseline_all_amount': 100e8,
             'waveform_info': quiet_wf, 'funds': []},
            {'burst_count': 0, 'scored_count': 12, 'min_breadth': 5, 'signal': False, 'items': []},
        )
        self.assertEqual(quiet['direction'], 'neutral')
        self.assertGreaterEqual(quiet['neutral_confidence'], 85)
        self.assertLessEqual(quiet['entry_confidence'], 10)
        self.assertLessEqual(quiet['exit_confidence'], 10)

    def test_scan_summary_only_and_china_turnover_bar_metadata(self):
        with TemporaryDirectory() as folder, closing(build_data(Path(folder))) as data:
            rule = {'id': 'turnover', 'source': 'snapshots', 'catalogue': 'securities',
                    'name_field': 'name', 'timezone': 'Asia/Shanghai', 'window_days': 20,
                    'min_samples': 5, 'threshold': 3, 'tolerance_seconds': 300,
                    'calendar': 'calendar:test'}
            data.update_registry(lambda _: {'sources': [
                {'id': 'snapshots'}, {'id': 'securities'},
                {'id': 'daily', 'storage_id': 'cn_a'},
            ], 'radars': [rule]})
            data.save_calendar('test', {'sessions': SESSIONS,
                'coverage': [{'start': SESSIONS[0], 'end': SESSIONS[-1]}]})
            data.put_rows('catalogue', [
                {'code': 'sh.510999', 'name': 'Surge ETF'},
                {'code': 'sz.159888', 'name': 'Quiet ETF'},
            ], keys=('code',))
            data.bind('securities', 'records', 'lake:catalogue')
            data.put_rows('observations', [
                *quotes(),
                {'code': 'sh.510999', 'data_at': NOW.isoformat(), 'price': 2, 'amount': 300, 'volume': 150},
                {'code': 'sz.159888', 'data_at': NOW.isoformat(), 'price': 2, 'amount': 10, 'volume': 5},
            ], keys=('code', 'data_at'))
            data.bind('snapshots', 'records', 'lake:observations')
            days = [f'2026-11-{d:02d}' for d in range(1, 26)]
            bars = [{'code': f'sh.60000{i}', 'date': day,
                     'close': 10.0 + (idx * 0.2 if idx % 2 == 0 else -idx * 0.1), 'amount': 1e8 * (i + 1)}
                    for i in range(5) for idx, day in enumerate(days)]
            data.put_rows('cn_a_bars', bars, keys=('code', 'date'))
            data.bind('cn_a', 'bars', 'lake:cn_a_bars')
            radar = Radar(data)
            try:
                with patch('radar.datetime') as clock:
                    clock.now.return_value = NOW
                    clock.fromisoformat.side_effect = datetime.fromisoformat
                    clock.combine.side_effect = datetime.combine
                    summary = radar.handle('radar.scan', {'summary_only': True})
                self.assertEqual(summary['total_count'], 2)
                self.assertEqual(summary['surge_count'], 1)
                self.assertEqual([i['code'] for i in summary['items']], ['sh.510999'])
                metrics, _ = radar.macro._china_breadth_metrics()
                turnover_m = next(m for m in metrics if m['key'] == 'cn_turnover')
                self.assertEqual(turnover_m['chart'], 'volume_bar')
                self.assertTrue(all(pt['sign'] in (1, -1) and 'adv_pct' in pt for pt in turnover_m['days']))
            finally:
                radar.close()
