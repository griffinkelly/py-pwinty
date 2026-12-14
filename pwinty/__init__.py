"""
Python client for the Prodigi (formerly Pwinty) print API, v5.

Copyright Sam Willis <sam.willis@gmail.com> 2014
http://www.github.com/samwillis/py-pwinty

Updated for Python 3.11 and the Prodigi v5 API.

Orders are placed in two steps, so nothing is printed before you are ready:

    >>> order = pwinty.Order.create(name='Jane Doe', line1='1 High St', townOrCity='London',
    ...                             postalOrZipCode='SW1A 1AA', countryCode='GB',
    ...                             shippingMethod='budget', merchantReference='1001')  # doctest: +SKIP
    >>> photo = order.photos.create(sku='GLOBAL-PHO-4X6', copies=1, sizing='fillPrintArea', finish='lustre')  # doctest: +SKIP
    >>> photo.assets.create(url='https://example.com/print.jpg', printArea='default')  # doctest: +SKIP
    >>> draft = order.create_draft(idempotency_key='1001-attempt-1')  # draft: nothing printed  # doctest: +SKIP
    >>> draft.wait_until_readable()  # doctest: +SKIP
    >>> draft.submit()      # validated and sent to production, or PwintyError  # doctest: +SKIP
    >>> draft.cancel()      # works on a draft; refused once in production  # doctest: +SKIP
"""

import json
import logging
import time

import requests  # The only non-standard requirement


log = logging.getLogger(__name__)

apikey = None       # Your Prodigi API key, with or without its sandbox_/live_ prefix
sandbox = False     # Without a prefix on apikey, picks sandbox_ (True) or live_ (False)

VERSION = '0.5.0'
API_VERSION = 'v5'

# v5 uses one host for both modes; the key's prefix selects sandbox or live.
API_URL = 'https://api.prodigi.com/%s/' % API_VERSION
# Kept for callers that read them; both point at the v5 host.
LIVE_API_URL = API_URL
SANDBOX_API_URL = API_URL

REQUEST_TIMEOUT = 30    # seconds per HTTP request

# Order statuses (v5 OrderStatus)
DRAFT = 'draft'
PENDING_SUBMISSION = 'pending_submission'
SUBMITTED = 'submitted'
IN_PRODUCTION = 'in_production'
ON_HOLD = 'on_hold'
PAUSED = 'paused'
CANCELLED = 'cancelled'
FAILED = 'failed'


def set_apikey(value):
    """
    Set the API key. Alternatively:
    >>> import pwinty
    >>> pwinty.apikey = "xxxxxxx"
    """
    global apikey
    apikey = value


def api_key_header():
    """
    The X-API-Key value: apikey as given if it already has its mode prefix,
    otherwise prefixed with sandbox_ or live_ according to `sandbox`.

    >>> import pwinty
    >>> pwinty.apikey, pwinty.sandbox = 'abc', True
    >>> pwinty.api_key_header()
    'sandbox_abc'
    >>> pwinty.sandbox = False
    >>> pwinty.api_key_header()
    'live_abc'
    >>> pwinty.apikey = 'sandbox_abc'
    >>> pwinty.api_key_header()
    'sandbox_abc'
    >>> pwinty.apikey, pwinty.sandbox = None, False
    """
    if not apikey:
        raise PwintyException('pwinty.apikey is not set')
    if apikey.startswith(('sandbox_', 'live_')):
        return apikey
    return ('sandbox_' if sandbox else 'live_') + apikey


def underscore_to_camelcase(value):
    """
    Converts underscore notation (something_named_this) to camelcase notation (somethingNamedThis)

    >>> underscore_to_camelcase('country_code')
    'countryCode'
    >>> underscore_to_camelcase('country')
    'country'
    >>> underscore_to_camelcase('price_GBP')
    'priceGBP'
    >>> underscore_to_camelcase('recommended_horizontal_resolution')
    'recommendedHorizontalResolution'
    >>> underscore_to_camelcase('postal_or_zip_code')
    'postalOrZipCode'
    >>> underscore_to_camelcase('test_ABC_test')
    'testABCTest'
    """
    words = value.split('_')
    return '%s%s' % (words[0], ''.join(x if x.isupper() else x.capitalize() for x in words[1:]))


def underscore_to_camelcase_dict(d):
    "Converts a dicts keys to camelcase"
    return {underscore_to_camelcase(key): value for key, value in d.items()}


def camelcase_to_underscore(value):
    """
    Converts camelcase notation (somethingNamedThis) to underscore notation (something_named_this)

    >>> camelcase_to_underscore('countryCode')
    'country_code'
    >>> camelcase_to_underscore('country')
    'country'
    >>> camelcase_to_underscore('priceGBP')
    'price_GBP'
    >>> camelcase_to_underscore('recommendedHorizontalResolution')
    'recommended_horizontal_resolution'
    >>> camelcase_to_underscore('postalOrZipCode')
    'postal_or_zip_code'
    >>> camelcase_to_underscore('testABCTest')
    'test_ABC_test'
    """
    length = len(value)
    out = ''
    for i in range(length):
        char = value[i]
        last_char = value[i-1]
        next_char = None
        if i != length-1:
            next_char = value[i+1]
        if i == 0 or char.islower():
            out += char
        elif last_char.islower():
            if next_char and next_char.isupper():
                out += '_%s' % char
            else:
                out += '_%s' % char.lower()
        else:
            if next_char and next_char.islower():
                out += '_%s' % char.lower()
            else:
                out += char
    return out


def _request(end_point, method, params=None, data=None, idempotency_key=None, timeout=REQUEST_TIMEOUT):
    """
    Call the v5 API and return the decoded JSON body ({} when empty).
    Raises a PwintyError subclass for any non-2xx response, carrying the v5
    error `type`, `message` and field-level `issues`.
    """
    headers = {'X-API-Key': api_key_header(), 'Accept': 'application/json'}
    if idempotency_key:
        headers['Idempotency-Key'] = str(idempotency_key)
    body = None
    if data is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(data)
    if params:
        params = underscore_to_camelcase_dict(params)

    r = requests.request(method, API_URL + end_point.lstrip('/'), headers=headers,
                         params=params, data=body, timeout=timeout)

    if 200 <= r.status_code < 300:
        if not r.content:
            return {}
        try:
            return r.json()
        except ValueError:
            return {}

    try:
        error = r.json()
    except ValueError:
        error = {}
    if not isinstance(error, dict):
        error = {}
    message = error.get('message') or r.text or r.reason
    error_type = error.get('type')
    issues = error.get('issues') or []
    correlation_id = r.headers.get('X-Correlation-Id')
    # a 404 straight after creating an order is expected (wait_until_readable)
    log.log(logging.INFO if r.status_code == 404 else logging.WARNING,
            'Prodigi %s %s -> %s %s: %s (correlation %s)',
            method, end_point, r.status_code, error_type, message, correlation_id)
    cls = _ERRORS.get(r.status_code, PwintyServerError if r.status_code >= 500 else PwintyError)
    raise cls(message, r.text, r.status_code, error_type=error_type, issues=issues,
              correlation_id=correlation_id)


class Resource(object):
    def __init__(self, json):
        self._json = json

    _json = {}
    _id_field_name = None
    _editable_fields = ()

    def keys(self):
        hide_keys = ('photos',)
        return [camelcase_to_underscore(key) for key in self._json.keys() if key not in hide_keys]

    def get_dict(self):
        return {key: self.__getattr__(key) for key in self.keys()}

    def get_json(self):
        return self._json

    def items(self):
        return self.get_dict().items()

    def values(self):
        return self.get_dict().values()

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        name = underscore_to_camelcase(name)
        if name in self._json:
            value = self._json[name]
            if isinstance(value, dict):
                value = Resource(value)
            elif isinstance(value, list):
                value = [Resource(v) if isinstance(v, dict) else v for v in value]
            return value
        else:
            raise AttributeError(name)

    def __setattr__(self, name, value):
        if name.startswith('_'):
            super().__setattr__(name, value)
            return
        nameC = underscore_to_camelcase(name)
        if nameC in self._json:
            if nameC in self._editable_fields:
                self._json[nameC] = value
            else:
                raise ValueError('Value readonly: %s' % name)
        else:
            super().__setattr__(name, value)


class Asset(Resource):
    """Artwork for one print area of an item: a public `url` (or an `assetId`)."""
    _id_field_name = 'id'

    @classmethod
    def create(cls, **kwargs):
        if 'url' not in kwargs and 'assetId' not in kwargs:
            raise PwintyException('url or assetId required')
        kwargs.setdefault('printArea', 'default')
        return cls(kwargs)


class PhotoAssets(object):
    """The assets of one Photo (item). Each item keeps its own list."""

    def __init__(self, photo):
        self._photo = photo

    def create(self, **kwargs):
        asset = Asset.create(**kwargs)
        self._photo._json.setdefault('assets', []).append(asset._json)
        return asset

    def all(self):
        return list(self._photo._json.get('assets', []))

    def clear(self):
        self._photo._json['assets'] = []
        return self._photo._json['assets']


class Photo(Resource):
    """An order item: a catalogue `sku`, a quantity and its artwork."""
    _id_field_name = 'id'
    _attributes = ('finish', 'color', 'frame', 'mount', 'wrap', 'paperType')

    @classmethod
    def create(cls, **kwargs):
        attributes = dict(kwargs.pop('attributes', None) or {})
        for name in cls._attributes:
            if name in kwargs:
                attributes[name] = str(kwargs.pop(name))
        if attributes:
            kwargs['attributes'] = attributes
        # v4's `copies` is v5's `quantity`
        if 'copies' in kwargs:
            kwargs.setdefault('quantity', kwargs.pop('copies'))
        if 'quantity' in kwargs:
            kwargs['quantity'] = int(kwargs['quantity'])
        kwargs.setdefault('assets', [])
        return cls(kwargs)

    @property
    def assets(self):
        return PhotoAssets(self)

    def refresh(self):
        """Kept for v4 callers: assets are already on the item."""
        return self._json


class OrderPhotos(object):
    """The items of one Order. Each order keeps its own list."""

    def __init__(self, order):
        self._order = order

    def create(self, **kwargs):
        photo = Photo.create(**kwargs)
        self._order._items.append(photo)
        return photo

    def get(self, id):
        for photo in self._order._items:
            if photo._json.get('id') == id:
                return photo
        raise PwintyMissingError('item %s not found' % id, '', 404)

    def all(self):
        return [p._json for p in self._order._items]

    def clear(self):
        self._order._items[:] = []
        return self._order._items


def _shipping_method(value):
    """
    v5 shipping methods are lower case.

    >>> _shipping_method('Budget')
    'budget'
    >>> _shipping_method('StandardPlus')
    'standardplus'
    """
    return str(value).lower() if value else value


class Order(Resource):
    _id_field_name = 'id'
    _editable_fields = ()
    _recipient = ('name', 'email', 'phoneNumber')
    _address = ('line1', 'line2', 'townOrCity', 'stateOrCounty', 'postalOrZipCode', 'countryCode',)

    def __init__(self, json, items=None, idempotency_key=None):
        super().__init__(json)
        self._items = list(items or [])
        self._idempotency_key = idempotency_key

    @classmethod
    def create(cls, **kwargs):
        """
        Build an order locally (nothing is sent). Address fields may be given
        flat (line1=..., countryCode=...); `idempotencyKey` is sent as the
        Idempotency-Key header when the draft is created.

        >>> o = Order.create(name='A B', line1='1 St', line2='', townOrCity='X', postalOrZipCode='1',
        ...                  countryCode='US', shippingMethod='Budget', idempotencyKey='k1')
        >>> o.get_json()['recipient']
        {'name': 'A B', 'address': {'line1': '1 St', 'townOrCity': 'X', 'postalOrZipCode': '1', 'countryCode': 'US'}}
        >>> o.get_json()['shippingMethod']
        'budget'
        """
        idempotency_key = kwargs.pop('idempotencyKey', None) or kwargs.pop('idempotency_key', None)
        recipient = dict(kwargs.pop('recipient', None) or {})
        address = dict(recipient.pop('address', None) or {})
        for name in cls._recipient:
            if name in kwargs:
                recipient[name] = kwargs.pop(name)
        for name in cls._address:
            if name in kwargs:
                address[name] = kwargs.pop(name)
        address = {k: v for k, v in address.items() if v not in (None, '')}
        recipient['address'] = address
        kwargs['recipient'] = recipient
        if 'shippingMethod' in kwargs:
            kwargs['shippingMethod'] = _shipping_method(kwargs['shippingMethod'])
        # `preferredShippingMethod` was the v3 name
        if 'preferredShippingMethod' in kwargs:
            kwargs.setdefault('shippingMethod', _shipping_method(kwargs.pop('preferredShippingMethod')))
        return cls(kwargs, idempotency_key=idempotency_key)

    @property
    def photos(self):
        return OrderPhotos(self)

    @property
    def id(self):
        return self._json.get('id')

    @property
    def status(self):
        return self._json.get('status')

    @property
    def allowed_actions(self):
        return list(self._json.get('allowedActions') or [])

    @property
    def issues(self):
        return list(self._json.get('issues') or [])

    def _body(self, items=None):
        body = {k: v for k, v in self._json.items() if k not in ('id', 'status', 'allowedActions')}
        body['items'] = list(items) if items is not None else self.photos.all()
        return body

    def create_draft(self, items=None, idempotency_key=None):
        """
        POST /orders without submitting: the order is a draft and nothing is
        printed. Unknown SKUs are refused here (PwintyBadInputError). Returns
        this order, now carrying the Prodigi id and status.
        """
        if self.id:
            raise PwintyException('order %s already exists' % self.id)
        body = self._body(items)
        if not body['items']:
            raise PwintyException('an order needs at least one item')
        body['submit'] = False
        res = _request('orders', 'POST', data=body,
                       idempotency_key=idempotency_key or self._idempotency_key)
        self._json = dict(res.get('data') or {})
        if not self.id:
            raise PwintyError('Prodigi returned no order id', json.dumps(res), 202)
        return self

    def wait_until_readable(self, timeout=15, interval=1):
        """
        A new order can briefly return 404 before it is stored. Poll until it
        reads back (updating this order) or raise PwintyMissingError.
        """
        deadline = time.monotonic() + timeout
        while True:
            try:
                return self.refresh()
            except PwintyMissingError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(interval)

    def refresh(self):
        """Re-read the order from Prodigi."""
        res = _request('orders/%s' % self.id, 'GET')
        self._json = dict(res.get('data') or {})
        return self

    def submit(self, idempotency_key=None):
        """
        Validate and submit a draft for fulfilment (POST /orders/{id}:submit).
        Raises PwintyBadInputError (type 'submit_failed') or PwintyConflictError
        when Prodigi refuses it; the order then stays a draft and can be
        cancelled. A submitted order is in production and can no longer be
        cancelled.
        """
        if not self.id:
            self.create_draft()
            self.wait_until_readable()
        res = _request('orders/%s:submit' % self.id, 'POST', idempotency_key=idempotency_key)
        self._json = dict(res.get('data') or self._json)
        return self

    def cancel(self, reason=None):
        """Cancel a draft (or a submitted order Prodigi still allows). Raises on refusal."""
        data = {'reason': str(reason)[:500]} if reason else {}
        res = _request('orders/%s:cancel' % self.id, 'POST', data=data)
        self._json = dict(res.get('data') or self._json)
        return self

    def save(self, **fields):
        """PATCH supplied fields (any field on a draft; only `recipient` once submitted)."""
        res = _request('orders/%s' % self.id, 'PATCH', data=fields)
        self._json = dict(res.get('data') or self._json)
        return self

    @classmethod
    def get(cls, id):
        res = _request('orders/%s' % normalize_order_id(id), 'GET')
        return cls(dict(res.get('data') or {}))

    @classmethod
    def list(cls, **params):
        res = _request('orders', 'GET', params=params)
        return [cls(dict(o)) for o in res.get('data') or []]


def normalize_order_id(order_id):
    """
    v5 ids are plain numeric strings; v4 ids were 'ord_<number>' with the same number.

    >>> normalize_order_id('ord_1221002')
    '1221002'
    >>> normalize_order_id(76323184816736768)
    '76323184816736768'
    """
    order_id = str(order_id)
    return order_id[4:] if order_id.startswith('ord_') else order_id


class PwintyException(Exception):
    pass


class PwintyError(PwintyException):
    def __init__(self, message, response, status_code, error_type=None, issues=None, correlation_id=None):
        super().__init__(message)
        self.message = message
        self.response = response
        self.status_code = status_code
        self.type = error_type
        self.issues = issues or []
        self.correlation_id = correlation_id

    def __str__(self):
        return '%s (%s)' % (self.message, self.status_code)


class PwintyBadInputError(PwintyError):
    def __init__(self, message, response, status_code=400, **kwargs):
        super().__init__(message, response, status_code, **kwargs)


class PwintyAuthError(PwintyError):
    def __init__(self, message, response, status_code=401, **kwargs):
        super().__init__(message, response, status_code, **kwargs)


class PwintyForbiddenError(PwintyError):
    def __init__(self, message, response, status_code=403, **kwargs):
        super().__init__(message, response, status_code, **kwargs)


class PwintyMissingError(PwintyError):
    def __init__(self, message, response, status_code=404, **kwargs):
        super().__init__(message, response, status_code, **kwargs)


class PwintyConflictError(PwintyError):
    def __init__(self, message, response, status_code=409, **kwargs):
        super().__init__(message, response, status_code, **kwargs)


class PwintyRateLimitError(PwintyError):
    def __init__(self, message, response, status_code=429, **kwargs):
        super().__init__(message, response, status_code, **kwargs)


class PwintyServerError(PwintyError):
    def __init__(self, message, response, status_code=500, **kwargs):
        super().__init__(message, response, status_code, **kwargs)


_ERRORS = {
    400: PwintyBadInputError,
    401: PwintyAuthError,
    403: PwintyForbiddenError,
    404: PwintyMissingError,
    409: PwintyConflictError,
    429: PwintyRateLimitError,
}


if __name__ == '__main__':
    import doctest
    doctest.testmod()
