from collab.cli import dashboard_rows


def test_dashboard_resources_use_their_own_freshness(monkeypatch):
    monkeypatch.setattr('collab.resources.time.time',lambda:100)
    snapshot={'participants':[{'id':'p_test','name':'tester','stats':{'resources':{
        'observed_at':99,'roles':{'daemon':{'complete':True,'rss_bytes':10*1024**3}},'machine':{}}}}]}
    row=dashboard_rows(snapshot,None)[0]
    assert any('daemon RSS exceeds 1 GiB' in line for line in row['resources'])
    snapshot['participants'][0]['stats']['resources']['observed_at']=1
    assert dashboard_rows(snapshot,None)[0]['resources']==['resources unknown (missing or stale sample)']


def test_dashboard_offline_does_not_render_old_resources(monkeypatch):
    monkeypatch.setattr('collab.resources.time.time',lambda:100)
    snapshot={'participants':[{'id':'p_test','name':'tester','stats':{'resources':{
        'observed_at':99,'roles':{'daemon':{'complete':True,'rss_bytes':10*1024**3}},'machine':{}}}}]}
    assert dashboard_rows(snapshot,None,live=False)[0]['resources']==['resources unknown (missing or stale sample)']


#: A small process of the test's own, with so many more threads than its first.
_OWNED = ("import sys, threading, time\n"
          "for _ in range(int(sys.argv[1])): threading.Thread(target=time.sleep, args=(600,), daemon=True).start()\n"
          "print('up', flush=True)\ntime.sleep(600)\n")


def _through_the_roster(live_server, tmp_path, monkeypatch, *, threads, settled):
    """What the roster shows of an owned process once `settled(resources)`, and its dashboard row.

    NOT THIS PROCESS. It was, and the sampler reads at most `MAX_THREADS` (64) threads of
    one: in the full suite, with 92 alive, it said «unknown», as it should, and the
    test failed however long it was given.

    Asked again until then, as the daemon asks again: a sample that is not ready
    within `PUBLISH_WAIT_SECONDS` is left out of that report and goes with the next."""
    import asyncio
    import subprocess
    import sys
    import time
    import httpx
    import pytest
    from collab import resources
    from collab.client import daemon
    from collab.client.exclusive import stamp_for
    from collab.compatibility import request_headers
    from collab.config import SessionProfile
    if not sys.platform.startswith('linux'):
        pytest.skip('actual procfs sampling requires Linux')
    profile = SessionProfile('s_test', live_server['base'], 'alice', 'guest',
                             live_server['host_token'], home=str(tmp_path))
    instance = daemon.Daemon(profile)
    # The sampler gives up after 100 ms on the clock: what that does has its own
    # tests (test_resources). These are about what WAS read reaching the roster.
    monkeypatch.setattr(resources, 'SAMPLE_SECONDS', 30)
    monkeypatch.setattr(daemon, 'share_stats_enabled', lambda: True)
    monkeypatch.setattr(daemon.peers, 'identity', lambda: {})
    async def no_skills():
        return []
    monkeypatch.setattr(instance, '_installed_skills', no_skills)
    async def publish_and_read():
        until = time.monotonic() + 60
        async with httpx.AsyncClient() as client:
            while True:
                await instance._report_stats(client)
                reply = await client.get(live_server['base'] + '/ext/collab/v1/participants',
                                         headers=request_headers(live_server['host_token']))
                assert reply.status_code == 200
                person = next(p for p in reply.json()['participants'] if p['name'] == 'alice')
                found = (person.get('stats') or {}).get('resources')
                if found and settled(found['roles']['daemon']):
                    return person
                assert time.monotonic() < until, f'no such sample in a minute; the last was {found}'
                await asyncio.sleep(0.05)
    owned = subprocess.Popen([sys.executable, '-c', _OWNED, str(threads)], stdout=subprocess.PIPE)
    try:
        assert owned.stdout.readline() == b'up\n'
        monkeypatch.setattr(resources, 'own_roots', lambda profile: {'daemon': [stamp_for(owned.pid)]})
        person = asyncio.run(publish_and_read())
    finally:
        owned.kill()
        owned.wait()
        owned.stdout.close()
    observed = person['stats']['resources']
    assert 'pid' not in observed['roles']['daemon']
    return observed['roles']['daemon'], dashboard_rows({'participants': [person]}, None)[0]['resources']


def test_real_process_sample_survives_daemon_http_hub_and_dashboard(live_server, tmp_path, monkeypatch):
    daemon, lines = _through_the_roster(live_server, tmp_path, monkeypatch, threads=0,
                                        settled=lambda role: role['rss_bytes'] is not None)
    assert daemon['rss_bytes'] > 0 and daemon['processes'] == 1 and daemon['complete'] is True
    assert any('daemon' in line and 'RSS' in line for line in lines)


def test_a_process_with_more_threads_than_are_read_is_said_to_be_unknown(live_server, tmp_path, monkeypatch):
    """The final answer for one, and no figure beside it: a sum over the part that was read
    would be shown as the whole."""
    from collab.resources import MAX_THREADS, METRICS
    daemon, lines = _through_the_roster(live_server, tmp_path, monkeypatch, threads=MAX_THREADS + 1,
                                        settled=lambda role: True)
    assert daemon == {**dict.fromkeys(METRICS), 'complete': False}
    assert 'daemon: resources unknown' in lines and not any('RSS' in line for line in lines)
