========================
Thermal RF/APG Direction
========================

After an RF or APG event is saved, WaveView waits about two minutes and then
classifies which river axis heated most. The result is written back onto the
WaveView event and, when possible, onto the related BMA bulletin.

The classifier uses the same rivers and rule as autoclass:

- Barat: Sat_1, Sat_2, Bebeng (autoclass ``kiri``, RF_1/APG_1)
- Selatan: Krasak, Boyong (autoclass ``kanan``, RF_2/APG_2)

Only BMA areas in those sets are used. ``Sat_1`` and ``Sat_2`` are separate
series. Other areas (Asap, Kubah_BD, Ref_Ki, Ref_Ka, Putih, Lamat, Senowo) are
ignored. For each river, the baseline is the median ``max_temp`` in the 10
minutes before the event and the peak is the highest value from the event to 2
minutes after. A river spikes when peak minus baseline is at least 5°C. If more
than one river spikes, the largest rise wins. If none spikes, both fields are
``Tidak terdeteksi``.

Enable the observer
===================

1. Set ``BMA_URL`` and ``BMA_API_KEY`` in the environment. The thermal request
   sends ``Authorization: Api-Key <BMA_API_KEY>``. Do not put the key in code.
2. Optional: ``THERMAL_DIRECTION_DELAY`` is the Celery countdown in seconds.
   The default is ``120``. An Event Observer Config ``data`` object may set
   ``delay`` to override that value for one volcano.
3. In Django admin, open App Config → Event Observer and add:

   - Name: ``bma.thermal_direction``
   - Is enabled: checked
   - Order: after the bulletin observer if the bulletin should exist first
   - Data: ``{}`` or ``{"delay": 120}``

The class must stay in ``EVENT_OBSERVER_REGISTRY``. Delete events are ignored.
Create and update both queue
``waveview.contrib.bma.thermal_direction.classify_thermal_direction``. The task
runs only when ``Event.type.code`` or ``Event.type.name`` is ``RF``, ``APG``,
``ROCKFALL``, or ``AWANPANAS`` (case-insensitive, exact match). VEPS stores
rockfall and awan panas guguran as ``ROCKFALL`` and ``AWANPANAS``.

Autoclass changes the event type with a queryset update, which does not reach
observers. When autoclass applies ``ROCKFALL`` or ``AWANPANAS``, it queues this
observer directly, so the result arrives about 150 + 120 seconds after the event.

What gets stored
================

``Event.note`` gains one block. A later run replaces that block and leaves the
rest of the note alone::

    [thermal-direction]
    hasil_akhir: Krasak
    arah: Selatan
    winner: Krasak
    classified_at: 2026-09-23T10:02:00+00:00
    [/thermal-direction]

BMA stores the winning river name on the bulletin field ``arah_kubah_termal``.
The bulletin id is ``refid`` when set, otherwise the event UUID hex, the same id
the ``bma.bulletin`` observer writes. The update is:

``PATCH {BMA_URL}/api/v1/crud/bulletin/<id>/arah_kubah_termal/``

with body ``{"arah_kubah_termal": "<hasil_akhir>"}``. ``hasil_akhir`` is the river
name, such as ``Krasak``, ``Boyong``, ``Bebeng``, ``Sat_1``, ``Sat_2``, or
``Tidak terdeteksi``.
A JSON ``null`` clears the field. The request uses the same
``Authorization: Api-Key <BMA_API_KEY>`` header.
``Event.note`` still keeps both the river name and ``arah`` (``Barat`` or
``Selatan``) for debugging. A failed bulletin call does not roll back the local
note. This write requires the BMA ``arah_kubah_termal`` column from
bpptkg/bma#11. Merge and deploy that change after the CHANGE COLUMN SQL,
then deploy this writer.

The thermal query is ``GET {BMA_URL}/api/v1/thermal-axis-jrg/`` with
``start`` (10 minutes before), ``end`` (2 minutes after), and
``field_types=max_temp``. BMA reads ``start``/``end`` as naive WIB
(``YYYY-MM-DD HH:MM:SS``); a ``Z`` suffix makes it return 500.
