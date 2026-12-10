import json
import ssl
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'src'))
from health_agent.client import Client, ProviderError


def client():
    item = Client.__new__(Client)
    item.model, item.url, item._secret = 'fake-model', 'https://example.invalid/v1/chat/completions', 'TEST_SECRET_DO_NOT_LOG'
    item._tls = ssl.create_default_context()
    return item


def test_first_call_required_and_serial_tools(monkeypatch):
    bodies = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, limit): return b'{"choices":[{"message":{"content":"{}"}}]}'
    def opened(request, **kwargs):
        bodies.append(json.loads(request.data))
        assert kwargs['context'].verify_mode == ssl.CERT_REQUIRED
        return Response()
    monkeypatch.setattr('urllib.request.urlopen', opened)
    c = client()
    c([{'role':'user','content':'query'}],[{'type':'function'}])
    c([{'role':'tool','content':'result'}],[{'type':'function'}])
    assert bodies[0]['tool_choice']['function']['name'] == 'statistics'
    assert bodies[0]['parallel_tool_calls'] is False
    assert 'tool_choice' not in bodies[1]


def test_provider_error_never_contains_secret(monkeypatch):
    count = []
    def fail(*a, **kw):
        count.append(1)
        raise urllib.error.HTTPError('https://example.invalid', 401, 'TEST_SECRET_DO_NOT_LOG', {}, None)
    monkeypatch.setattr('urllib.request.urlopen', fail)
    with pytest.raises(ProviderError, match='http_401') as exc:
        client()([{'role':'user','content':'query'}])
    assert 'TEST_SECRET' not in str(exc.value) and len(count) == 1


def http_error(code, message='', headers=None):
    import io
    return urllib.error.HTTPError('https://example.invalid', code, 'secret provider text', headers or {},
                                 io.BytesIO(json.dumps({'error': {'message': message}}).encode()))


class GoodResponse:
    headers = {'x-litellm-call-id': 'request-123', 'x-litellm-attempted-retries': '1'}
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, limit):
        return b'{"choices":[{"message":{"content":"{}"}}],"usage":{"total_tokens":20}}'


def test_transient_failure_then_success_preserves_attempts(monkeypatch):
    calls, events, sleeps = [], [], []
    def opened(request, **kwargs):
        calls.append(request.data)
        if len(calls) == 1:
            raise http_error(400, 'There are no healthy deployments for this model TEST_SECRET_DO_NOT_LOG',
                             {'x-litellm-call-id':'failure-123', 'Authorization':'TEST_SECRET_DO_NOT_LOG'})
        return GoodResponse()
    monkeypatch.setattr('urllib.request.urlopen', opened)
    monkeypatch.setattr('time.sleep', sleeps.append)
    c = client(); c.event_sink = events.append
    result = c([{'role':'user','content':'synthetic'}])
    assert calls[0] == calls[1] and sleeps == [2]
    assert [e['event'] for e in events] == ['transport_start','transport_failure','transport_start','transport_success']
    assert result['_transport_attempts'][0]['category'] == 'no_healthy_deployments'
    assert result['_transport_attempts'][0]['usage'] is None
    assert result['usage']['total_tokens'] == 20
    assert 'TEST_SECRET' not in json.dumps(events) and 'Authorization' not in json.dumps(events)


def test_retry_bound_stops_at_five(monkeypatch):
    calls, sleeps, events = [], [], []
    def opened(*args, **kwargs):
        calls.append(1); raise http_error(503)
    monkeypatch.setattr('urllib.request.urlopen', opened)
    monkeypatch.setattr('time.sleep', sleeps.append)
    c = client(); c.event_sink = events.append
    with pytest.raises(ProviderError, match='attempts=5'):
        c([{'role':'user','content':'synthetic'}])
    assert len(calls) == 5 and sleeps == [2,4,8,16]
    assert events[-1]['retry'] is False
    assert len([e for e in events if e['event']=='transport_failure']) == 5


@pytest.mark.parametrize('code',[400,401,403,404,422])
def test_permanent_http_errors_not_retried(monkeypatch,code):
    calls=[]
    def opened(*args,**kwargs):
        calls.append(1); raise http_error(code,'invalid field')
    monkeypatch.setattr('urllib.request.urlopen',opened)
    monkeypatch.setattr('time.sleep',lambda _: pytest.fail('must not sleep'))
    with pytest.raises(ProviderError,match=f'http_{code}'):
        client()([{'role':'user','content':'synthetic'}])
    assert len(calls)==1


@pytest.mark.parametrize('deadline,expected',[('7',7),('0',0),('31',None),('invalid',None)])
def test_retry_after_observed_without_exceeding_limit(monkeypatch,deadline,expected):
    calls,sleeps=[],[]
    def opened(*args,**kwargs):
        calls.append(1)
        if len(calls)==1: raise http_error(429,headers={'Retry-After':deadline})
        return GoodResponse()
    monkeypatch.setattr('urllib.request.urlopen',opened)
    monkeypatch.setattr('time.sleep',sleeps.append)
    if expected is None:
        with pytest.raises(ProviderError): client()([{'role':'user','content':'synthetic'}])
        assert len(calls)==1 and not sleeps
    else:
        client()([{'role':'user','content':'synthetic'}])
        assert sleeps==[expected] and len(calls)==2


def test_tls_failure_stops(monkeypatch):
    events=[]
    def opened(*args,**kwargs): raise urllib.error.URLError(ssl.SSLCertVerificationError())
    monkeypatch.setattr('urllib.request.urlopen',opened)
    monkeypatch.setattr('time.sleep',lambda _: pytest.fail('must not retry'))
    c=client();c.event_sink=events.append
    with pytest.raises(ProviderError): c([{'role':'user','content':'synthetic'}])
    assert events[-1]['retry'] is False and events[-1]['usage'] is None


@pytest.mark.parametrize('error',[TimeoutError(),urllib.error.URLError('unknown result')])
def test_unknown_network_failure_remains_unknown_after_recovery(monkeypatch,error):
    calls,events,sleeps=[],[],[]
    def opened(*args,**kwargs):
        calls.append(1)
        if len(calls)==1: raise error
        return GoodResponse()
    monkeypatch.setattr('urllib.request.urlopen',opened)
    monkeypatch.setattr('time.sleep',sleeps.append)
    c=client();c.event_sink=events.append
    result=c([{'role':'user','content':'synthetic'}])
    failure=result['_transport_attempts'][0]
    assert failure['outcome_unknown'] is True and failure['usage'] is None
    assert failure['retry'] is True and sleeps==[2] and len(calls)==2


def test_network_timeout_exhaustion_is_bounded(monkeypatch):
    calls=[]
    def opened(*args,**kwargs): calls.append(1); raise TimeoutError()
    monkeypatch.setattr('urllib.request.urlopen',opened)
    monkeypatch.setattr('time.sleep',lambda _:None)
    with pytest.raises(ProviderError,match='attempts=5'):
        client()([{'role':'user','content':'synthetic'}])
    assert len(calls)==5
