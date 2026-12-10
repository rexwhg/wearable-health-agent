"""One OpenAI-compatible resource. No credential or HTTP response body in errors."""
import json
import logging
import re
import os
import ssl
import time
import urllib.error
import urllib.request
from copy import copy
from urllib.parse import urlsplit

from .schema import canonical

RETRY_POLICY = {'max_attempts': 5, 'backoff_seconds': [2, 4, 8, 16],
                'max_retry_after_seconds': 30,
                'http_statuses': [429, 500, 502, 503, 504],
                'http_400_message': 'There are no healthy deployments for this model',
                'ambiguous_network_result': 'retry_with_unknown_usage'}


def error_details(error):
    """Read bounded error data in memory; never log provider text or arbitrary headers."""
    try:
        payload = json.loads(error.read(16_384))
        message = payload.get('error', {}).get('message', '')
    except (ValueError, TypeError, AttributeError, OSError):
        message = ''
    routing = error.code == 400 and isinstance(message, str) and RETRY_POLICY['http_400_message'] in message
    return 'no_healthy_deployments' if routing else f'http_{error.code}', routing or error.code in RETRY_POLICY['http_statuses']


def safe_headers(headers, secret):
    result = {}
    for key in ('x-litellm-call-id', 'x-request-id', 'x-litellm-attempted-retries', 'x-litellm-attempted-fallbacks'):
        value = (headers or {}).get(key)
        if value and secret not in value and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
            result[key] = value
    return result


def retry_delay(headers, attempt):
    value = (headers or {}).get('Retry-After')
    if value is None:
        return RETRY_POLICY['backoff_seconds'][attempt-1]
    try:
        seconds = int(value)
    except (ValueError, TypeError):
        return None  # Do not retry earlier than an unparsed server deadline.
    return seconds if 0 <= seconds <= RETRY_POLICY['max_retry_after_seconds'] else None


class ProviderError(RuntimeError):
    pass


def provider_configuration():
    base_url = os.environ.get('HEALTH_AGENT_BASE_URL', '').rstrip('/')
    model = os.environ.get('HEALTH_AGENT_MODEL', '')
    url = urlsplit(base_url)
    if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment or not model:
        raise ProviderError('https_base_url_and_model_required')
    return base_url, model


class Client:
    def __init__(self, event_sink=None):
        self.event_sink = event_sink
        base_url, self.model = provider_configuration()
        self.url = base_url + '/chat/completions'
        self._secret = os.environ.get('HEALTH_AGENT_API_KEY', '')
        if not self._secret:
            raise ProviderError('credential_unavailable')
        self._tls = ssl.create_default_context()
        self._proxy = None

    def __call__(self, messages, tools=None):
        body = {'model': self.model, 'messages': messages, 'temperature': 0, 'max_tokens': 4096}
        if tools:
            body['tools'] = tools
            body['parallel_tool_calls'] = False
            # The local router already established a supported data query. Require
            # retrieval before a first answer; subsequent tool choice is model-driven.
            if not any(m['role'] == 'tool' for m in messages):
                body['tool_choice'] = {'type': 'function', 'function': {'name': 'statistics'}}
        request = urllib.request.Request(self.url, data=canonical(body).encode(), headers={
            'Authorization': 'Bearer ' + self._secret, 'Content-Type': 'application/json'})
        started = time.perf_counter()
        attempts = []
        for attempt in range(1, RETRY_POLICY['max_attempts'] + 1):
            stamp = time.perf_counter()
            self.emit({'event': 'transport_start', 'attempt': attempt, 'time': time.time()})
            try:
                result, headers = self.send(request)
            except urllib.error.HTTPError as exc:
                category, transient = error_details(exc)
                headers = safe_headers(exc.headers, self._secret)
                delay = retry_delay(exc.headers, attempt) if transient and attempt < RETRY_POLICY['max_attempts'] else None
                exc.close()
                entry = {'event': 'transport_failure', 'attempt': attempt, 'http_status': exc.code,
                         'category': category, 'headers': headers, 'retry': delay is not None,
                         'delay_seconds': delay, 'usage': None, 'elapsed_ms': (time.perf_counter()-stamp)*1000}
                attempts.append(entry)
                self.emit(entry)
                if delay is None:
                    raise ProviderError(f'http_{exc.code}; {category}; attempts={attempt}; retry_stopped') from None
                time.sleep(delay)
                continue
            except ProviderError as exc:
                unknown = str(exc) == 'network_result_unknown'
                delay = retry_delay({}, attempt) if unknown and attempt < RETRY_POLICY['max_attempts'] else None
                entry = {'event': 'transport_failure', 'attempt': attempt, 'category': str(exc),
                         'retry': delay is not None, 'delay_seconds': delay, 'outcome_unknown': unknown,
                         'usage': None, 'elapsed_ms': (time.perf_counter()-stamp)*1000}
                attempts.append(entry)
                self.emit(entry)
                if delay is None:
                    raise ProviderError(f'{exc}; attempts={attempt}; retry_stopped') from None
                time.sleep(delay)
                continue
            entry = {'event': 'transport_success', 'attempt': attempt, 'headers': safe_headers(headers, self._secret),
                     'usage': result.get('usage'), 'elapsed_ms': (time.perf_counter()-stamp)*1000}
            attempts.append(entry)
            self.emit(entry)
            result['_transport_attempts'] = attempts
            result['_latency_ms'] = (time.perf_counter()-started)*1000
            return result

    def emit(self, event):
        sink = getattr(self, 'event_sink', None)
        if sink:
            sink(event)
        elif event['event'] == 'transport_failure':
            logging.getLogger(__name__).warning('%s', canonical(event))

    def send(self, request):
        try:
            if getattr(self, '_proxy', None):
                request = copy(request)
                request.add_header('Host', urlsplit(request.full_url).netloc)
                request.set_proxy(self._proxy, 'http')
            with urllib.request.urlopen(request, timeout=120, context=self._tls) as response:
                raw = response.read(8_000_001)
                headers = getattr(response, 'headers', {})
            if len(raw) > 8_000_000:
                raise ProviderError('response_too_large')
            result = json.loads(raw)
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError):
                raise ProviderError('tls_certificate_verification_failed; request_not_sent') from None
            raise ProviderError('network_result_unknown') from None
        except (TimeoutError, OSError):
            raise ProviderError('network_result_unknown') from None
        except (ValueError, TypeError):
            raise ProviderError('invalid_provider_json') from None
        if not isinstance(result, dict) or not isinstance(result.get('choices'), list) or not result['choices']:
            raise ProviderError('missing_provider_choices')
        return result, headers
