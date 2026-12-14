"""Unit tests for the v5 client. Requests are faked; nothing reaches Prodigi.

Run: python -m unittest discover -s tests   (and: python -m doctest pwinty/__init__.py)
"""
import json
import unittest
from unittest import mock

import pwinty


class FakeResponse(object):
    def __init__(self, status_code, body=None, headers=None):
        self.status_code = status_code
        self._body = body
        self.content = b'' if body is None else json.dumps(body).encode()
        self.text = self.content.decode()
        self.headers = headers or {}
        self.reason = 'reason'

    def json(self):
        if self._body is None:
            raise ValueError('no body')
        return self._body


def order_body(order_id='76323184816736768', status='draft', actions=('submit', 'update', 'cancel')):
    return {'data': {'id': order_id, 'status': status, 'allowedActions': list(actions)}}


def build_order():
    order = pwinty.Order.create(
        name='Jane Doe', line1='1 Main St', line2='Apt 7', townOrCity='Chicago', stateOrCounty='IL',
        postalOrZipCode='60602', countryCode='US', shippingMethod='Budget', merchantReference='27',
        idempotencyKey='27-abc')
    photo = order.photos.create(sku='GLOBAL-PHO-4X6', copies=2, sizing='fillPrintArea', finish='lustre')
    photo.assets.create(url='https://example.com/a.jpg', printArea='default')
    return order


class V5ClientTests(unittest.TestCase):
    def setUp(self):
        pwinty.apikey = 'key123'
        pwinty.sandbox = True
        patcher = mock.patch('pwinty.requests.request')
        self.request = patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        pwinty.apikey = None
        pwinty.sandbox = False

    def sent(self, call_index=-1):
        args, kwargs = self.request.call_args_list[call_index]
        body = json.loads(kwargs['data']) if kwargs.get('data') else None
        return args[0], args[1], kwargs['headers'], body

    def test_create_draft_sends_v5_body_and_idempotency_header(self):
        self.request.return_value = FakeResponse(202, order_body())
        order = build_order()
        order.create_draft()

        method, url, headers, body = self.sent()
        self.assertEqual((method, url), ('POST', 'https://api.prodigi.com/v5/orders'))
        self.assertEqual(headers['X-API-Key'], 'sandbox_key123')
        self.assertEqual(headers['Idempotency-Key'], '27-abc')
        self.assertIs(body['submit'], False)
        self.assertEqual(body['shippingMethod'], 'budget')
        self.assertEqual(body['merchantReference'], '27')
        self.assertEqual(body['recipient'], {'name': 'Jane Doe', 'address': {
            'line1': '1 Main St', 'line2': 'Apt 7', 'townOrCity': 'Chicago', 'stateOrCounty': 'IL',
            'postalOrZipCode': '60602', 'countryCode': 'US'}})
        self.assertEqual(body['items'], [{'sku': 'GLOBAL-PHO-4X6', 'quantity': 2, 'sizing': 'fillPrintArea',
                                          'attributes': {'finish': 'lustre'},
                                          'assets': [{'url': 'https://example.com/a.jpg', 'printArea': 'default'}]}])
        self.assertNotIn('idempotencyKey', body)
        self.assertEqual(order.id, '76323184816736768')
        self.assertEqual(order.status, 'draft')

    def test_explicit_items_replace_builder_items(self):
        self.request.return_value = FakeResponse(202, order_body())
        order = build_order()
        order.create_draft(items=[{'sku': 'X', 'quantity': 1, 'assets': [{'url': 'u'}]}])
        self.assertEqual(self.sent()[3]['items'], [{'sku': 'X', 'quantity': 1, 'assets': [{'url': 'u'}]}])

    def test_orders_do_not_share_items(self):
        a = build_order()
        b = pwinty.Order.create(name='B', line1='x', townOrCity='y', postalOrZipCode='1', countryCode='US')
        self.assertEqual(len(a.photos.all()), 1)
        self.assertEqual(b.photos.all(), [])
        b.photos.create(sku='S', copies=1).assets.create(url='u')
        self.assertEqual(len(a.photos.all()), 1)
        self.assertEqual(a.photos.all()[0]['assets'], [{'url': 'https://example.com/a.jpg', 'printArea': 'default'}])

    def test_empty_line2_is_left_out(self):
        order = pwinty.Order.create(name='A', line1='x', line2='', townOrCity='y', postalOrZipCode='1', countryCode='US')
        self.assertNotIn('line2', order.get_json()['recipient']['address'])

    def test_submit_and_cancel_use_colon_actions(self):
        self.request.side_effect = [FakeResponse(202, order_body()),
                                    FakeResponse(200, order_body(status='in_production', actions=['update']))]
        order = build_order().create_draft()
        order.submit()
        self.assertEqual(self.sent()[:2], ('POST', 'https://api.prodigi.com/v5/orders/76323184816736768:submit'))
        self.assertEqual(order.status, 'in_production')

        self.request.side_effect = [FakeResponse(200, order_body(status='cancelled', actions=[]))]
        order.cancel('payment failed')
        method, url, headers, body = self.sent()
        self.assertEqual((method, url), ('POST', 'https://api.prodigi.com/v5/orders/76323184816736768:cancel'))
        self.assertEqual(body, {'reason': 'payment failed'})
        self.assertEqual(order.status, 'cancelled')

    def test_submit_failure_raises_bad_input_with_type(self):
        self.request.side_effect = [FakeResponse(202, order_body()), FakeResponse(400, {
            'type': 'submit_failed', 'message': 'The postal code is not a valid US zip code format.'},
            headers={'X-Correlation-Id': 'corr-1'})]
        order = build_order().create_draft()
        with self.assertRaises(pwinty.PwintyBadInputError) as ctx:
            order.submit()
        self.assertEqual(ctx.exception.type, 'submit_failed')
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(ctx.exception.correlation_id, 'corr-1')
        self.assertIn('postal code', ctx.exception.message)

    def test_status_codes_map_to_errors(self):
        for code, cls in [(401, pwinty.PwintyAuthError), (404, pwinty.PwintyMissingError),
                          (409, pwinty.PwintyConflictError), (429, pwinty.PwintyRateLimitError),
                          (502, pwinty.PwintyServerError)]:
            self.request.side_effect = [FakeResponse(code, {'type': 't', 'message': 'm'})]
            with self.assertRaises(cls):
                pwinty.Order.get('1')

    def test_wait_until_readable_retries_404(self):
        self.request.side_effect = [FakeResponse(202, order_body()),
                                    FakeResponse(404, {'type': 'not_found', 'message': 'nope'}),
                                    FakeResponse(200, order_body())]
        order = build_order().create_draft()
        with mock.patch('pwinty.time.sleep'):
            order.wait_until_readable(timeout=5)
        self.assertEqual(self.request.call_count, 3)

    def test_wait_until_readable_gives_up(self):
        self.request.side_effect = [FakeResponse(202, order_body())] + [
            FakeResponse(404, {'type': 'not_found', 'message': 'nope'})] * 50
        order = build_order().create_draft()
        with mock.patch('pwinty.time.sleep'), mock.patch('pwinty.time.monotonic', side_effect=[0, 0, 1, 2, 99]):
            with self.assertRaises(pwinty.PwintyMissingError):
                order.wait_until_readable(timeout=5)

    def test_get_accepts_v4_ids(self):
        self.request.return_value = FakeResponse(200, order_body('1221002', 'in_production'))
        order = pwinty.Order.get('ord_1221002')
        self.assertEqual(self.sent()[:2], ('GET', 'https://api.prodigi.com/v5/orders/1221002'))
        self.assertEqual(order.status, 'in_production')

    def test_live_prefix_when_not_sandbox(self):
        pwinty.sandbox = False
        self.request.return_value = FakeResponse(200, order_body())
        pwinty.Order.get('1')
        self.assertEqual(self.sent()[2]['X-API-Key'], 'live_key123')

    def test_draft_needs_items(self):
        order = pwinty.Order.create(name='A', line1='x', townOrCity='y', postalOrZipCode='1', countryCode='US')
        with self.assertRaises(pwinty.PwintyException):
            order.create_draft()
        self.request.assert_not_called()

    def test_timeout_is_set(self):
        self.request.return_value = FakeResponse(200, order_body())
        pwinty.Order.get('1')
        self.assertEqual(self.request.call_args[1]['timeout'], pwinty.REQUEST_TIMEOUT)


if __name__ == '__main__':
    unittest.main()
