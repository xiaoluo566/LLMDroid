"""B's reproducible command-line experiment tools (no model configuration is written)."""
import argparse
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'LLMDroid-Droidbot'))
sys.path.append(str(ROOT / 'LLMDroid-Droidbot' / 'droidbot'))
from maestro.case_export import canonical_hash, digest_file, write_json
from maestro.experiment import build_matrix, independent_evaluate, summarize, validate_goal
from maestro.oracle_agent import ORACLE_INSTRUCTION


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    plan = sub.add_parser('plan')
    plan.add_argument('--goals', required=True, help='JSON array of reviewed fixed goals')
    plan.add_argument('--out', required=True)
    plan.add_argument('--repeats', type=int, default=3)
    summary = sub.add_parser('summarize')
    summary.add_argument('--matrix', required=True)
    summary.add_argument('--runs', required=True)
    summary.add_argument('--out', required=True)
    evaluate = sub.add_parser('evaluate')
    evaluate.add_argument('--run', required=True)
    evaluate.add_argument('--private-spec', required=True)
    check = sub.add_parser('preflight')
    check.add_argument('--adb', default='adb')
    run = sub.add_parser('run')
    run.add_argument('--matrix', required=True)
    run.add_argument('--goals', required=True)
    run.add_argument('--run-id', required=True)
    run.add_argument('--apk', required=True)
    run.add_argument('--device', required=True)
    run.add_argument('--snapshot', required=True)
    run.add_argument('--adb', default='adb')
    run.add_argument('--runs', default=str(ROOT / 'runs'))
    run.add_argument('--model', default=os.environ.get('MAESTRO_MODEL'))
    run.add_argument('--provider', choices=['openai-compatible', 'minimax'], default='openai-compatible')
    batch = sub.add_parser('batch', help='Serial batch; no implicit retries')
    batch.add_argument('--matrix', required=True)
    batch.add_argument('--goals', required=True)
    batch.add_argument('--environment', required=True, help='JSON map package -> APK, device, snapshot, adb')
    batch.add_argument('--runs', default=str(ROOT / 'runs'))
    batch.add_argument('--model', default=os.environ.get('MAESTRO_MODEL'))
    batch.add_argument('--provider', choices=['openai-compatible', 'minimax'], default='openai-compatible')
    batch.add_argument('--group', choices=['B0', 'B1', 'M', 'A1', 'A2', 'A3'])
    args = parser.parse_args(argv)
    if args.command == 'plan':
        goals = load(args.goals)
        matrix = build_matrix(goals, args.repeats)
        write_json(args.out, matrix)
        print(json.dumps(dict(planned=len(matrix), status='PLANNED_ONLY'), ensure_ascii=False))
    elif args.command == 'summarize':
        result = summarize(load(args.matrix), args.runs)
        write_json(args.out, result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == 'evaluate':
        print(json.dumps(independent_evaluate(args.run, load(args.private_spec)), ensure_ascii=False))
    elif args.command == 'preflight':
        try:
            devices = subprocess.run([args.adb, 'devices', '-l'], capture_output=True,
                                     text=True, timeout=15, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            devices = 'ADB_UNAVAILABLE'
        print(json.dumps(dict(python=platform.python_version(), adb=devices,
              model_configured=bool(os.environ.get('OPENAI_API_KEY') and os.environ.get('MAESTRO_MODEL')),
              note='No API call performed; secret values never displayed'), ensure_ascii=False, indent=2))
    elif args.command == 'run':
        execute(args)
    elif args.command == 'batch':
        environment, goals = load(args.environment), {g['goal_id']: g for g in load(args.goals)}
        for row in load(args.matrix):
            if args.group and row['group'] != args.group:
                continue
            app = goals[row['goal_id']]['package']
            config = environment[app]
            run_args = argparse.Namespace(**vars(args))
            run_args.run_id = row['run_id']
            run_args.apk, run_args.device = config['apk'], config['device']
            run_args.snapshot, run_args.adb = config['snapshot'], config.get('adb', 'adb')
            execute(run_args)


def execute(args):
    rows = [r for r in load(args.matrix) if r['run_id'] == args.run_id]
    if len(rows) != 1:
        raise ValueError('Run ID must occur exactly once in frozen matrix')
    row = rows[0]
    goals = [g for g in load(args.goals) if g['goal_id'] == row['goal_id']]
    if len(goals) != 1:
        raise ValueError('Missing or duplicate goal')
    goal = validate_goal(goals[0])
    if canonical_hash(goal) != row['goal_sha256']:
        raise ValueError('Goal changed after matrix freeze')
    if not goal.get('reviewed') or not goal.get('observation_ref'):
        raise ValueError('Goal must be reviewed against an actual UI observation before real runs')
    if args.snapshot != goal['reset']['snapshot']:
        raise ValueError('Snapshot differs from pre-registered initial state')
    provider = getattr(args, 'provider', 'openai-compatible')
    if provider == 'minimax' and row['group'] == 'B0':
        raise ValueError('B0 original model client is not adapted to MiniMax; no baseline run was started')
    minimax = None
    if provider == 'minimax':
        sys.path.insert(0, str(ROOT / 'experiments'))
        from minimax_credentials_b import existing_minimax
        minimax = existing_minimax()
        args.model = args.model or minimax.model
    if (not minimax and not os.environ.get('OPENAI_API_KEY')) or not args.model:
        raise ValueError('Model configuration missing; no device reset or paid request performed')
    apk = Path(args.apk).resolve()
    apk_hash = digest_file(apk)
    if apk_hash != goal.get('apk_sha256'):
        raise ValueError('APK does not match reviewed goal')
    output = Path(args.runs).resolve() / row['run_id']
    if output.exists():
        raise ValueError('Run directory exists; reruns require a new registered run ID and reason')
    # One physical device is leased, preventing simultaneous runners.
    leases = ROOT / '.local-b' / 'leases'
    leases.mkdir(parents=True, exist_ok=True)
    lease = leases / (canonical_hash(args.device) + '.lock')
    descriptor = os.open(lease, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(descriptor, str(os.getpid()).encode('ascii'))
        subprocess.run([args.adb, '-s', args.device, 'emu', 'avd', 'snapshot', 'load', args.snapshot],
                       check=True, capture_output=True, timeout=60)
        manifest = dict(row, started_at=datetime.now(timezone.utc).isoformat(), ended_at=None,
             commit=git('rev-parse', 'HEAD'), branch=git('branch', '--show-current'),
             working_tree_dirty=bool(git('status', '--porcelain')), apk_sha256=apk_hash,
             device=args.device, device_snapshot=args.snapshot, model=args.model,
             python=platform.python_version(), backend='LLMDroid-Droidbot', provider=provider,
             backend_version=git('rev-parse', 'HEAD'), evaluator_version='maestro-b-independent/1',
             prompt_sha256=canonical_hash(dict(oracle=ORACLE_INSTRUCTION,
                              fixed_runtime=digest_file(ROOT / 'LLMDroid-Droidbot/droidbot/maestro/fixed_runtime.py'))),
             budget_sha256=canonical_hash(goal['budget']), config_sha256=canonical_hash(dict(model=args.model,
                        base_url=minimax.base_url if minimax else os.environ.get('OPENAI_BASE_URL'),
                        group=row['group'], provider=provider, effort='low' if minimax else None)),
             rerun_reason=None, original_run_id=None)
        local = ROOT / '.local-b' / row['run_id']
        local.mkdir(parents=True, exist_ok=False)
        write_json(local / 'goal.json', goal)
        write_json(local / 'manifest.json', manifest)
        env = dict(os.environ, MAESTRO_GOAL_FILE=str(local / 'goal.json'),
                   MAESTRO_MANIFEST_FILE=str(local / 'manifest.json'), MAESTRO_MODEL=args.model,
                   LLMDROID_MAESTRO='0', MAESTRO_PROVIDER=provider)
        if minimax:
            env.update(MINIMAX_API_KEY=minimax.api_key, MINIMAX_BASE_URL=minimax.base_url)
        output.mkdir(parents=True)
        command = [sys.executable, 'start.py', '-d', args.device, '-a', str(apk),
                   '-o', str(output), '-policy', 'dfs_greedy' if row['group'] == 'B0' else 'maestro_fixed',
                   '-is_emulator', '-keep_app', '-keep_env', '-grant_perm', '-interval', '1',
                   '-coverage', 'time',
                   '-count', str(goal['budget']['events']), '-timeout', str(goal['budget']['seconds'])]
        # Original B0 is a descriptive tool baseline, not a fair Goal-conditioned opponent.
        if row['group'] == 'B0':
            write_json(output / 'manifest.json', manifest)
            write_json(output / 'goal.json', goal)
        with (output / 'process.log').open('w', encoding='utf-8') as log:
            try:
                result = subprocess.run(command, cwd=ROOT / 'LLMDroid-Droidbot', env=env,
                           stdout=log, stderr=subprocess.STDOUT, timeout=goal['budget']['seconds'] + 120)
                returncode, reason = result.returncode, 'Process terminated without complete runtime artifacts'
            except subprocess.TimeoutExpired:
                returncode, reason = None, 'Process timeout; write outcome unknown; no automatic rerun'
        if not (output / 'metrics.json').exists():
            write_json(output / 'manifest.json', dict(manifest, ended_at=datetime.now(timezone.utc).isoformat()))
            write_json(output / 'metrics.json', dict(status='UNKNOWN' if returncode is None else 'ENV_FAILURE',
                       reason=reason, returncode=returncode, tokens=None, coverage=None))
        print(json.dumps(dict(run_id=row['run_id'], output=str(output), returncode=returncode)))
    finally:
        os.close(descriptor)
        lease.unlink()


if __name__ == '__main__':
    main()
