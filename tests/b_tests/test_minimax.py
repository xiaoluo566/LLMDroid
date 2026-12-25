from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from droidbot.maestro.decision_backend import ModelRequest, ResponseFormatError
from droidbot.maestro.minimax_backend import MiniMaxBackend, MiniMaxAPIError


def backend(document, status=200):
    session = Mock()
    session.post.return_value = SimpleNamespace(status_code=status, json=lambda: document)
    return MiniMaxBackend('test-placeholder', 'MiniMax-M3.1-Flash', session=session), session


def test_only_final_text_is_parsed_and_usage_preserved():
    b, session = backend(dict(content=[{'type': 'thinking', 'thinking': 'provider-private-block'},
                         {'type': 'text', 'text': '{"value":null}'}],
                         usage=dict(input_tokens=123, output_tokens=45), stop_reason='end_turn'))
    response = b.complete(ModelRequest('data', 'req', {'instruction': 'schema'}, 5))
    assert response.data == {'value': None}
    assert (response.input_tokens, response.output_tokens) == (123, 45)
    assert 'provider-private-block' not in repr(response)
    session.post.assert_called_once()
    kwargs = session.post.call_args.kwargs
    assert kwargs['allow_redirects'] is False and kwargs['timeout'] == 5
    assert kwargs['json']['max_tokens'] == 2048
    assert kwargs['json']['output_config'] == {'effort': 'low'}
    assert b.call_metadata[0]['stop_reason'] == 'end_turn'


@pytest.mark.parametrize('content,stop', [('{bad}', 'end_turn'), ('{"ok":true}', 'max_tokens')])
def test_invalid_or_truncated_response_keeps_usage(content, stop):
    b, _ = backend(dict(content=[dict(type='text', text=content)], stop_reason=stop,
                        usage=dict(input_tokens=5, output_tokens=6)))
    with pytest.raises(ResponseFormatError) as error:
        b.complete(ModelRequest('oracle', 'req', {}))
    assert (error.value.input_tokens, error.value.output_tokens) == (5, 6)


def test_retired_model_error_is_recorded_and_credential_redacted():
    b, session = backend({'type': 'error', 'error': {'type': 'not_found_error',
                    'message': 'retired test-placeholder'}}, 404)
    with pytest.raises(MiniMaxAPIError) as error:
        b.complete(ModelRequest('planner', 'req', {}))
    assert error.value.status_code == 404 and 'test-placeholder' not in str(error.value)
    assert b.calls == 1


def test_bad_domain_and_empty_request_never_send():
    with pytest.raises(ValueError):
        MiniMaxBackend('key', 'model', 'https://untrusted.invalid/anthropic')
    b, session = backend({})
    with pytest.raises(ValueError):
        b.complete(ModelRequest('data', '', {}))
    session.post.assert_not_called()


def test_non_json_service_error_fails_closed():
    b, session = backend({})
    session.post.return_value.json = Mock(side_effect=ValueError('not json'))
    with pytest.raises(MiniMaxAPIError):
        b.complete(ModelRequest('data', 'req', {}))
