import base64
import csv
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import dependencies as dag, main, recovery_demo as demo
from app.spaces import create_app
from _sandbox_loop import SandboxLoop

URL = '/demo/recovery'


def payload(sales, order=None):
    result = {'sales': base64.b64encode(sales).decode()}
    if order is not None:
        result['order'] = base64.b64encode(order).decode()
    return result


@pytest.fixture(params=['hub', 'space'])
def client(request, tmp_path):
    app = main.app if request.param == 'hub' else create_app(tmp_path, '')
    return TestClient(app, backend_options={'loop_factory': SandboxLoop})


def test_order_roundtrip_and_change_after_review(client):
    original, new, old = [client.get(URL, params={'file': f}).content for f in ('sales', 'supplement', 'order')]
    assert client.post(URL, json=payload(original, old)).json()['matches']
    body = payload(new, old)
    result = client.post(URL, json=body).json()
    assert not result['matches'] and result['rows'][0]['delta'] == 50
    assert result['rows'][1]['sales_reused'] and result['rows'][1]['order_reused']
    headers = {'If-Match': '"' + result['version'] + '"'}
    for export in ('order', 'bundle'):
        assert client.post(URL + '?export=' + export, json=payload(original), headers=headers).status_code == 409
    revised = client.post(URL + '?export=order', json=body, headers=headers).content
    assert list(csv.reader(io.StringIO(revised.decode('utf-8-sig'))))[1] == ['蓝牙耳机', '130']
    assert client.post(URL, json=payload(new, revised)).json()['matches']
    wrong = revised.replace(b'130', b'131')
    assert client.post(URL, json=payload(new, wrong)).json()['rows'][0]['delta'] == -1
    bundle = client.post(URL + '?export=bundle', json=body, headers=headers)
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        assert archive.read('补货单.csv') == revised
        assert archive.read('渠道销量.csv') == new
        assert json.loads(archive.read('核对记录.json')) == result
        assert {key: dag.digest(archive.read(key)) for key in result['sha256']} == result['sha256']


def test_user_csv_and_equal_totals(client):
    custom = demo.table(demo.HEADER, ('福州', 20, 230), ('厦门', 100, 0))
    first, second = client.post(URL, json=payload(custom)).json()['tasks']
    assert first['recomputed'] and not second['recomputed']
    custom = demo.table(demo.HEADER, ('福州', 0, 0), ('厦门', 13, 98), ('杭州', 4, 9))
    data = client.post(URL, json=payload(custom)).json()
    assert data['channels'] == 3
    assert [line['required'] for line in data['rows']] == [0, 27]


def test_incomplete_input_cannot_export(client):
    for bad in (b'', b'\xff', demo.ORIGINAL.replace(b'100', b''), demo.ORIGINAL.replace(b'100', b'-6'),
                demo.table(demo.HEADER, ('重复', 1, 2), ('重复', 2, 1))):
        assert client.post(URL, json=payload(bad)).status_code == 422
    assert client.post(URL, json=payload(demo.ORIGINAL, demo.SUPPLEMENT)).status_code == 422
    assert client.post(URL, content=b' ' * 25000).status_code == 413
    assert client.post(URL + '?export=order', json=payload(demo.ORIGINAL)).status_code == 409
    assert client.get(URL + '?file=unknown').status_code == 404
    assert client.post(URL, json={'sales': 'invalid'}).status_code == 422
    assert client.post(URL, json={'sales': '', 'task': 'other'}).status_code == 422
