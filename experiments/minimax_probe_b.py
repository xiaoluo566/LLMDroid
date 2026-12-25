"""One real request through the existing A-side compatible backend; no device action."""
import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'LLMDroid-Droidbot'))


def main():
    from minimax_credentials_b import existing_minimax
    from openai import OpenAI
    from droidbot.maestro.case_export import write_json
    from droidbot.maestro.decision_backend import ModelRequest, OpenAICompatibleBackend
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True)
    parser.add_argument('--anthropic', action='store_true', help='Use the original CC Switch protocol')
    parser.add_argument('--model', help='Explicit supported MiniMax model; records an override without editing CC Switch')
    args = parser.parse_args()
    cfg = existing_minimax()
    model = args.model or cfg.model
    started = time.monotonic()
    result = dict(kind='REAL_MINIMAX_API_PROBE', started_at=datetime.now(timezone.utc).isoformat(),
                  model=model, configured_model=cfg.model, base_url=cfg.base_url, credential_source=cfg.source,
                  model_calls=1, device_events=0, auto_retries=0)
    if args.anthropic:
        from droidbot.maestro.minimax_backend import MiniMaxBackend
        backend = MiniMaxBackend(cfg.api_key, model, cfg.base_url.removesuffix('/v1') + '/anthropic', max_tokens=512)
        result['protocol'] = 'anthropic-messages'
        try:
            response = backend.complete(ModelRequest('api_probe', 'minimax-anthropic-probe-1',
                       {'instruction': 'Return exactly the JSON object {"ok":true}.'}, 30))
            result.update(status='PASS' if response.data == {'ok': True} else 'FAIL',
                          input_tokens=response.input_tokens, output_tokens=response.output_tokens)
        except Exception as error:
            result.update(status='FAIL', error_type=type(error).__name__,
                          http_status=getattr(error, 'status_code', None),
                          error_code=getattr(error, 'code', None),
                          message=str(error).replace(cfg.api_key, '[redacted]'),
                          input_tokens=getattr(error, 'input_tokens', None),
                          output_tokens=getattr(error, 'output_tokens', None))
        result['elapsed_seconds'] = time.monotonic() - started
        write_json(args.out, result)
        print(result)
        return
    with OpenAI(api_key=cfg.api_key, base_url=cfg.base_url, max_retries=0, timeout=30) as client:
        backend = OpenAICompatibleBackend(client, model)
        try:
            response = backend.complete(ModelRequest('api_probe', 'minimax-probe-1',
                       {'instruction': 'Return exactly the JSON object {"ok":true}.'}, 30))
            result.update(status='PASS' if response.data == {'ok': True} else 'FAIL',
                          input_tokens=response.input_tokens, output_tokens=response.output_tokens,
                          provider_request_id=None)
        except Exception as error:
            result.update(status='FAIL', error_type=type(error).__name__,
                          http_status=getattr(error, 'status_code', None),
                          input_tokens=getattr(error, 'input_tokens', None),
                          output_tokens=getattr(error, 'output_tokens', None))
    result['elapsed_seconds'] = time.monotonic() - started
    write_json(args.out, result)
    print(result)


if __name__ == '__main__':
    main()
