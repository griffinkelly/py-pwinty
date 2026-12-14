py-pwinty
=========

A small Python client for the [Prodigi print API](https://www.prodigi.com/print-api/docs/) (formerly Pwinty), **v5**.
Attributes are available in CamelCase as well as under_score notation.


Requirements
------------

* Python 3.10+
* [requests](https://requests.readthedocs.io/)


Keys and modes
--------------

v5 uses one host, `https://api.prodigi.com/v5`. The key's prefix picks the mode:
`sandbox_<key>` (nothing is printed, shipped or charged) or `live_<key>`.

    import pwinty
    pwinty.apikey = "xxxxxxx"   # with or without its sandbox_/live_ prefix
    pwinty.sandbox = True       # without a prefix: True sends sandbox_, False sends live_


Placing an order: draft, then submit
-----------------------------------

Orders are created as **drafts**. Nothing is printed until the draft is submitted,
and a draft can always be cancelled. Once submitted, an order goes into production
and generally can no longer be cancelled.

    order = pwinty.Order.create(
        name='Jane Doe',
        line1='1 Main St',
        line2='Apt 7',
        townOrCity='Chicago',
        stateOrCounty='IL',
        postalOrZipCode='60602',
        countryCode='US',
        shippingMethod='budget',
        merchantReference='1001',
        idempotencyKey='1001-attempt-1',   # sent as the Idempotency-Key header
    )

    photo = order.photos.create(sku='GLOBAL-PHO-4X6', copies=1, sizing='fillPrintArea', finish='lustre')
    photo.assets.create(url='https://example.com/print.jpg', printArea='default')

    order.create_draft()          # unknown SKUs are refused here (PwintyBadInputError)
    order.wait_until_readable()   # a new order can 404 for a moment
    try:
        order.submit()            # validates and sends to production
    except pwinty.PwintyError as e:
        print(e.type, e.message)  # e.g. submit_failed: invalid zip code
        order.cancel('not submitted')

`submit()` does not check that Prodigi can download the artwork: make sure every
asset URL is publicly downloadable before submitting.

Other calls: `pwinty.Order.get(id)` (v4 `ord_123` ids are accepted), `order.refresh()`,
`order.save(recipient={...})`, `pwinty.Order.list(status='in_production')`.


Errors
------

Non-2xx responses raise a `PwintyError` subclass carrying `status_code`, the v5 error
`type`, `message`, field-level `issues` and the `correlation_id` to quote to Prodigi:
`PwintyBadInputError` (400), `PwintyAuthError` (401), `PwintyForbiddenError` (403),
`PwintyMissingError` (404), `PwintyConflictError` (409), `PwintyRateLimitError` (429),
`PwintyServerError` (5xx).


Upgrading from 0.4 (v4 API)
---------------------------

* `order.submit()` used to create *and* submit in one call. Now call `create_draft()`
  first (or `submit()` on an order with no id does both).
* Order ids are plain numeric strings, up to 17+ digits (v4: `ord_1234567`). Store them
  in a 64-bit column.
* `shippingMethod` values are lower case (`'Budget'` is converted for you).
* `copies` is sent as `quantity`; `finish` and other attributes go into `attributes`.
* Items and assets are now kept per order (0.4 shared them between all orders in a process).


Tests
-----

    python -m unittest discover -s tests
    python -m doctest pwinty/__init__.py
