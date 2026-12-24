"""Retry policy and provider-fallback contract.

The scheduler used to wait a flat five minutes after any failure, which turned
a suspended stock into a job that returned to the queue forever. These tests
pin the three-way split that replaced it: the wire earns a retry, the market
gets its silence accepted, and anything unrecognised waits instead of spinning.
"""

import unittest
from unittest.mock import patch

from collect.core import RETRY_BASE, RETRY_CAP, RETRY_LIMIT, retry_delay, retry_verdict
from collect.sources import Sources


class RetryVerdictTests(unittest.TestCase):
    def test_wire_failures_earn_a_retry(self):
        for text in ('SSLError: UNEXPECTED_EOF_WHILE_READING',
                     'HTTPSConnectionPool: Max retries exceeded with url',
                     'URLError: <urlopen error timed out>',
                     'ConnectionResetError: connection reset by peer',
                     'CollectionError: 网络接收错误。'):
            self.assertEqual(retry_verdict(text), 'retry', text)

    def test_market_silence_is_an_answer_not_a_failure(self):
        # A suspended or delisted stock legitimately returns nothing. Asking
        # again, or asking a rival provider, cannot manufacture a bar.
        self.assertEqual(
            retry_verdict('CollectionError: daily source has no observations in the requested range'),
            'fact')
        self.assertEqual(
            retry_verdict('300114: security is not in the registered catalogue'),
            'fact')

    def test_an_expired_broker_capability_blocks_the_whole_source(self):
        # The proxy address is inherited by every child; the capability that
        # makes it work dies with the session that issued it. Left as a per-code
        # error it would fail 5224 securities one at a time.
        from collect.methods import source_block

        class BrokerProtocolError(RuntimeError):
            pass

        self.assertEqual(
            source_block(BrokerProtocolError('execution capability 已过期')),
            'proxy_unavailable')
        self.assertEqual(source_block(RuntimeError('upstream NameResolutionError')), 'dns_unavailable')
        self.assertEqual(
            source_block(RuntimeError('login failed: 黑名单用户，请与管理员联系')),
            'provider_blocked')
        self.assertEqual(
            source_block(RuntimeError('HTTPError: HTTP 429 Too Many Requests')),
            'provider_blocked')
        self.assertEqual(
            retry_verdict('CollectionError: login failed: 黑名单用户，请与管理员联系'),
            'retry')
        self.assertEqual(retry_verdict('HTTPError: HTTP 429 Too Many Requests'), 'retry')
        self.assertIsNone(source_block(ValueError('one notice is required')))

    def test_unknown_failures_are_not_pretended_to_be_network_errors(self):
        self.assertEqual(retry_verdict('DataError: column type differs: date'), 'blocked')
        self.assertEqual(retry_verdict('OutOfMemoryException: failed to allocate'), 'blocked')
        self.assertEqual(retry_verdict(None), 'blocked')


class RetryDelayTests(unittest.TestCase):
    def test_backoff_grows_then_caps(self):
        with patch('collect.core.random.uniform', return_value=0):
            self.assertEqual(retry_delay(1), RETRY_BASE)
            self.assertEqual(retry_delay(2), RETRY_BASE * 2)
            # The fourth wait would be 2400s uncapped; the ceiling stops a long
            # outage from pushing the next attempt past the night.
            self.assertEqual(retry_delay(4), RETRY_CAP)

    def test_the_first_wait_is_exact_so_a_due_target_stays_due(self):
        # Schedulers compare next_at against an exact instant. Jitter on the
        # first wait would move a target off its own boundary.
        for sampled in (0, 4.5, 999):
            with patch('collect.core.random.uniform', return_value=sampled):
                self.assertEqual(retry_delay(1), RETRY_BASE)

    def test_later_waits_spread_out_without_lifting_the_ceiling(self):
        with patch('collect.core.random.uniform', return_value=30):
            self.assertEqual(retry_delay(2), RETRY_BASE * 2 + 30)

    def test_retries_end_instead_of_spinning_forever(self):
        self.assertIsNone(retry_delay(RETRY_LIMIT + 1))
        self.assertIsNone(retry_delay(RETRY_LIMIT + 40))


class _Registry:
    """The minimum a Sources instance needs: a registry it can read."""

    def __init__(self, sources):
        self.sources = sources

    def registry(self):
        return {'sources': self.sources}


class FallbackTests(unittest.TestCase):
    base = {'name': 'daily', 'method': 'sina_daily', 'frequency': 'daily',
            'defaults': {}, 'data_type': 'daily'}

    def sources(self, *descriptors):
        return Sources(_Registry(list(descriptors)))

    def test_declared_backups_come_back_in_priority_order(self):
        made = self.sources({**self.base, 'id': 'daily', 'default': True,
                             'fallback': ['eastmoney_daily', 'second']},
                            {**self.base, 'id': 'eastmoney_daily', 'default': False},
                            {**self.base, 'id': 'second', 'default': False})
        self.assertEqual([item['id'] for item in made.fallbacks('daily')],
                         ['eastmoney_daily', 'second'])

    def test_unknown_backups_are_skipped_rather_than_crashing(self):
        made = self.sources({**self.base, 'id': 'daily', 'default': True,
                             'fallback': ['ghost']})
        self.assertEqual(made.fallbacks('daily'), [])

    def test_a_source_without_backups_reports_none(self):
        made = self.sources({**self.base, 'id': 'daily', 'default': True})
        self.assertEqual(made.fallbacks('daily'), [])

    def test_fallback_must_be_a_list_of_identities(self):
        with self.assertRaises(TypeError):
            self.sources({**self.base, 'id': 'daily', 'default': True,
                          'fallback': 'eastmoney_daily'})


if __name__ == '__main__':
    unittest.main()


class SourcePollBackoffTests(unittest.TestCase):
    """A source-level poll must not become a one-minute retry loop."""

    def test_wire_failure_backs_off_and_success_clears_the_streak(self):
        import tempfile
        from pathlib import Path
        from collect.core import Collect, RETRY_BASE, RETRY_CAP
        from collect.methods import Methods
        from collect.sources import Sources
        from market import build_data

        with tempfile.TemporaryDirectory() as root:
            bus = build_data(Path(root))
            try:
                sources = Sources(bus)
                sources.register({'id': 'poll', 'name': 'Poll', 'method': 'fixture',
                                  'frequency': 'snapshot', 'defaults': {}})
                methods = Methods(bus)
                collect = Collect(sources, methods)
                try:
                    calls = []

                    def fail(*_):
                        calls.append('fail')
                        raise ConnectionRefusedError(61, 'Connection refused')

                    methods.handlers['fixture'] = fail
                    with patch('collect.core.time.time', return_value=1_700_000_000):
                        first = collect.schedule('poll', {'enabled': True, 'interval_seconds': 60})
                    collect._tick_source(first, 1_700_000_000 + 61)
                    saved = collect._state('collection_schedules', 'poll')
                    self.assertEqual(saved['failure_streak'], 1)
                    self.assertGreaterEqual(saved['next_at'] - (1_700_000_000 + 61), RETRY_BASE)
                    self.assertLessEqual(saved['next_at'] - (1_700_000_000 + 61), RETRY_CAP + 30)

                    methods.handlers['fixture'] = lambda *_: {
                        'records': [], 'raw': [], 'scope': {}}
                    collect._tick_source(saved, saved['next_at'])
                    after = collect._state('collection_schedules', 'poll')
                    self.assertEqual(after['failure_streak'], 0)
                    self.assertLessEqual(after['next_at'] - saved['next_at'], 61)
                finally:
                    collect.close()
            finally:
                bus.close()


class AutoMarketFallbackTests(unittest.TestCase):
    """Automatic market collection must fail fast on provider bans and switch to backups."""

    @staticmethod
    def _tencent_line(compact: str, name: str, close: str, prev: str, vol: str,
                      stamp: str, pct: str, turn: str, pe_dyn: str, pb: str, pe_ttm: str) -> str:
        fields = ['0'] * 55
        fields[0] = '1'
        fields[1] = name
        fields[2] = compact[2:]
        fields[3] = close
        fields[4] = prev
        fields[6] = vol
        fields[30] = stamp
        fields[32] = pct
        fields[38] = turn
        fields[39] = pe_dyn
        fields[46] = pb
        fields[52] = pe_ttm
        return f'v_{compact}="' + '~'.join(fields) + '";'

    def test_tencent_daily_factors_enforces_strict_pit_and_st_suspended_flags(self):
        from collect.methods import TencentDailyFactors

        payload = '\n'.join([
            self._tencent_line('sh600000', '浦发银行', '10.50', '10.00', '12000',
                               '20261224161400', '5.00', '1.25', '6.1', '0.52', '5.90'),
            self._tencent_line('sh600084', '*ST尼雅', '6.20', '6.20', '0',
                               '20261224161400', '0.00', '0.00', '-12.3', '2.10', ''),
            self._tencent_line('sz000001', '平安银行', '11.20', '11.00', '5000',
                               '20261223161400', '1.82', '0.80', '4.8', '0.50', '4.70'),
        ])
        handler = TencentDailyFactors({}, transport=lambda _url: payload)
        packet = handler.collect({
            'codes': ['sh.600000', 'sh.600084', 'sz.000001'],
            'start': '2026-12-24',
            'end': '2026-12-24',
        })
        by_code = {row['code']: row for row in packet['records']}
        # Out-of-range 2026-12-23 quote must NOT be fabricated onto 2026-12-24.
        self.assertEqual(set(by_code), {'sh.600000', 'sh.600084'})
        self.assertEqual(by_code['sh.600000']['isST'], 0.0)
        self.assertEqual(by_code['sh.600000']['tradestatus'], 1.0)
        self.assertAlmostEqual(by_code['sh.600000']['peTTM'], 5.90)
        self.assertAlmostEqual(by_code['sh.600000']['pbMRQ'], 0.52)
        self.assertAlmostEqual(by_code['sh.600000']['turn'], 1.25)
        self.assertAlmostEqual(by_code['sh.600000']['pctChg'], 5.00)
        self.assertNotIn('close', by_code['sh.600000'])
        self.assertEqual(by_code['sh.600084']['isST'], 1.0)
        self.assertEqual(by_code['sh.600084']['tradestatus'], 0.0)
        self.assertAlmostEqual(by_code['sh.600084']['peTTM'], -12.3)

    def test_market_collection_fails_fast_on_blacklist_and_switches_to_backup(self):
        import tempfile
        from pathlib import Path
        from collect.core import Collect
        from collect.methods import Methods, ProviderError, TencentDailyFactors
        from collect.sources import Sources
        from market import build_data

        with tempfile.TemporaryDirectory() as root:
            bus = build_data(Path(root))
            try:
                bus.save_calendar('cn_a', {
                    'sessions': ['2026-12-23', '2026-12-24'],
                    'coverage': [{'start': '2026-12-23', 'end': '2026-12-24'}],
                })
                bus.update_registry(lambda reg: {
                    **reg,
                    'markets': [{
                        'scope': 'CN_TEST',
                        'name': '沪深测试',
                        'dataset_id': 'cn_a',
                        'calendar': 'calendar:cn_a',
                        'currency': 'CNY',
                        'timezone': 'Asia/Shanghai',
                        'session_open': '09:30',
                        'session_close': '15:00',
                        'collect': {
                            'batch_size': 25,
                            'default': ['daily_baostock'],
                            'data': {
                                'daily_baostock': {
                                    'source': 'daily_factors',
                                    'codes': ['sh.600000', 'sh.600084'],
                                },
                            },
                        },
                    }],
                })
                sources = Sources(bus)
                sources.register({
                    'id': 'daily_factors',
                    'name': 'BaoStock 因子',
                    'provider': 'BaoStock',
                    'method': 'blocked_primary',
                    'data_type': 'daily_factors',
                    'dataset_id': 'cn_a',
                    'storage_id': 'cn_a_factors',
                    'calendar': 'calendar:cn_a',
                    'frequency': 'daily',
                    'price_basis': 'raw',
                    'fields': ['tradestatus', 'isST', 'turn', 'pctChg', 'peTTM', 'pbMRQ', 'psTTM', 'pcfNcfTTM'],
                    'defaults': {
                        'fields': ['date', 'code', 'tradestatus', 'isST', 'turn', 'pctChg', 'peTTM', 'pbMRQ', 'psTTM', 'pcfNcfTTM'],
                        'adjustment': '3',
                        'frequency': 'd',
                    },
                    'fallback': ['tencent_daily_factors'],
                })
                sources.register({
                    'id': 'tencent_daily_factors',
                    'name': '腾讯收盘因子备源',
                    'provider': 'Tencent',
                    'method': 'tencent_daily_factors',
                    'data_type': 'daily_factors',
                    'dataset_id': 'cn_a',
                    'storage_id': 'cn_a_factors',
                    'calendar': 'calendar:cn_a',
                    'frequency': 'daily',
                    'price_basis': 'raw',
                    'fields': ['tradestatus', 'isST', 'turn', 'pctChg', 'peTTM', 'pbMRQ'],
                    'defaults': {
                        'fields': ['date', 'code', 'tradestatus', 'isST', 'turn', 'pctChg', 'peTTM', 'pbMRQ'],
                    },
                })
                methods = Methods(bus)
                primary_calls = []

                def banned_primary(_source, _req):
                    primary_calls.append(1)
                    raise ProviderError('login failed: 黑名单用户，请与管理员联系')

                payload = '\n'.join([
                    self._tencent_line('sh600000', '浦发银行', '10.50', '10.00', '12000',
                                       '20261224161400', '5.00', '1.25', '6.1', '0.52', '5.90'),
                    self._tencent_line('sh600084', '*ST尼雅', '6.20', '6.20', '0',
                                       '20261224161400', '0.00', '0.00', '-12.3', '2.10', ''),
                ])
                methods.handlers['blocked_primary'] = banned_primary
                methods.handlers['tencent_daily_factors'] = lambda _src, req: TencentDailyFactors(
                    {}, transport=lambda _url: payload
                ).collect(req)

                collect = Collect(sources, methods)
                try:
                    # Pre-populate 2026-12-23 so only 2026-12-24 is missing (mirrors live gap).
                    methods.publish(sources.get('daily_factors'), {
                        'request': {'codes': ['sh.600000', 'sh.600084'], 'start': '2026-12-23',
                                    'end': '2026-12-23', 'frequency': 'daily', 'price_basis': 'raw', 'adjustment': '3'},
                        'frequency': 'daily', 'price_basis': 'raw', 'adjustment': '3',
                        'scope': {'codes': ['sh.600000', 'sh.600084'], 'start': '2026-12-23', 'end': '2026-12-23'},
                        'raw': [{'provider': 'seed'}],
                        'records': [
                            {'date': '2026-12-23', 'code': 'sh.600000', 'tradestatus': 1.0, 'isST': 0.0, 'raw_page': 0},
                            {'date': '2026-12-23', 'code': 'sh.600084', 'tradestatus': 1.0, 'isST': 1.0, 'raw_page': 0},
                        ],
                    })
                    bus.save_manifest('cn_a', {
                        'schema': 3,
                        'calendar': 'calendar:cn_a',
                        'inputs': {'bars': bus.source('cn_a_factors', 'bars')},
                        'fields': {},
                        'scope': {'symbols': ['sh.600000', 'sh.600084'], 'universe': 'CN_TEST'},
                    })
                    out = collect.run({'market': 'CN_TEST', 'command': 'latest', 'end': '2026-12-24'},
                                      renew_catalogue=False)
                    # Fail-fast circuit breaker: stopped after stock #1 instead of hammering every code.
                    self.assertEqual(len(primary_calls), 1)
                    self.assertEqual(out['outcome'], 'succeeded')
                    self.assertEqual(out['failures'], [])
                    self.assertEqual(out['coverage_pending'], 0)
                    self.assertEqual(out['jobs'][0]['source_id'], 'tencent_daily_factors')
                    self.assertEqual(out['jobs'][0]['fallback_from'], 'daily_factors')
                    self.assertEqual(out['jobs'][0]['records'], 2)

                    # Verify pending_days is now completely satisfied in cn_a_factors.
                    rem = methods.pending_days(
                        sources.get('daily_factors'), ['sh.600000', 'sh.600084'],
                        start='2026-12-23', end='2026-12-24',
                    )
                    self.assertEqual(rem, {})

                    # Verify Control Room event surfaces automatic failover.
                    card = collect.console()[0]
                    details = [ev['detail'] for ev in card['events']]
                    self.assertTrue(any('自动切备源' in d for d in details), details)
                finally:
                    collect.close()
            finally:
                bus.close()
