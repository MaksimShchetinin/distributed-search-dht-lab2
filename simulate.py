"""Reproducible paired simulation. Python 3.11+, standard library only."""
import argparse
import csv
import hashlib
import json
import random
from collections import deque
from pathlib import Path


def topology(w, h):
    return [tuple(yy*w+xx for xx, yy in (
        ((x-1)%w,y), ((x+1)%w,y), (x,(y-1)%h), (x,(y+1)%h)))
        for y in range(h) for x in range(w)]


def can(src, dst, live, known, graph, cfg):
    w, h = cfg['width'], cfg['height']
    x, y = dst % w, dst // w

    def distance(node):
        dx, dy = abs(node % w-x), abs(node // w-y)
        return min(dx,w-dx) + min(dy,h-dy)

    node, hops, sent, elapsed = src, 0, 0, 0
    link, limit = cfg['link_ms'], cfg['timeout_ms']
    while node != dst:
        candidates = sorted((distance(v), v) for v in known[node]
                            if distance(v) < distance(node))
        for _, v in candidates:
            cost = link if v in live else cfg['retry_ms']
            if elapsed >= limit:
                return None, limit, sent
            sent += 1
            elapsed += cost
            if v in live:
                node = v
                hops += 1
                break
        else:
            return None, limit, sent
    delivered = min(hops, max(0, (limit-elapsed)//link))
    elapsed += hops*link
    return (hops, elapsed, sent+hops) if elapsed <= limit else (None, limit, sent+delivered)


def flood(src, dst, live, graph, cfg):
    if src == dst:
        return 0, 0, 0
    depth = [-1]*len(graph)
    depth[src] = 0
    queue = deque([(src, -1)])
    total = 0
    while queue:
        node, parent = queue.popleft()
        if depth[node] == cfg['flood_ttl']:
            continue
        for v in graph[node]:
            if v == parent:
                continue
            total += 1
            if depth[v] == -1 and v in live:
                depth[v] = depth[node]+1
                queue.append((v, node))
    hops = depth[dst]
    elapsed = 2*hops*cfg['link_ms']
    if hops < 0:
        return None, cfg['timeout_ms'], total
    if elapsed > cfg['timeout_ms']:
        returned = max(0, (cfg['timeout_ms']-hops*cfg['link_ms'])//cfg['link_ms'])
        return None, cfg['timeout_ms'], total+returned
    return hops, elapsed, total+hops


def write(path, fields, rows):
    with path.open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerows(rows)


def run(cfg, output):
    output.mkdir(parents=True, exist_ok=True)
    graph = topology(cfg['width'], cfg['height'])
    nodes = set(range(len(graph)))
    seconds = cfg['duration_s']
    requests = cfg['requests']
    rng = random.Random(cfg['request_seed'])
    source_draws = [rng.getrandbits(64) for _ in range(requests)]
    targets = [int.from_bytes(hashlib.sha256(rng.randbytes(16)).digest()[:8], 'big')
               % len(graph) for _ in range(requests)]
    lookups, inputs, samples, events = [], [], [], []
    for scenario, waves in cfg['scenarios'].items():
        rng = random.Random(cfg['failure_seed'])
        failed = [(start, stop, sorted(rng.sample(range(len(graph)),
                   round(len(graph)*cfg['failure_fraction'])))) for start,stop in waves]
        events.extend((scenario, start, stop,node) for start,stop,ids in failed for node in ids)
        observed = nodes
        known = graph
        index = 0
        for second in range(seconds):
            offline = next((set(ids) for start,stop,ids in failed if start <= second < stop), set())
            live = nodes-offline
            active = sorted(live)
            probes = replies = 0
            if second % cfg['probe_interval_s'] == cfg['probe_offset_s']:
                observed = live
                known = [tuple(v for v in edges if v in observed) for edges in graph]
                probes = 4*len(live)
                replies = sum(len(known[v]) for v in live)
            sizes = [len(known[v]) for v in live]
            samples.append((scenario,'CAN',second,len(live),sum(sizes),
                            sum(v*v for v in sizes),probes+replies))
            samples.append((scenario,'ping-pong',second,len(live),4*len(live),16*len(live),0))
            while index < requests and index*seconds//requests == second:
                src = active[source_draws[index] % len(active)]
                dst = targets[index]
                time = index*seconds/requests
                inputs.append((scenario,index,time,src,dst))
                for name, result in (
                    ('CAN',can(src,dst,live,known,graph,cfg)),
                    ('ping-pong',flood(src,dst,live,graph,cfg))):
                    hops, ms, messages = result
                    lookups.append((scenario,name,index,time,hops is not None,hops,ms,messages))
                index += 1
    write(output/'requests.csv',('scenario','lookup','time_s','source','owner'),inputs)
    write(output/'events.csv',('scenario','offline_s','return_s','node'),events)
    write(output/'lookups.csv',('scenario','algorithm','lookup','time_s','ok','hops','ms','messages'),lookups)
    write(output/'state.csv',('scenario','algorithm','second','active','entries','entries_squared','maintenance'),samples)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=Path('config.json'))
    parser.add_argument('--out',type=Path,required=True)
    args = parser.parse_args()
    run(json.loads(args.config.read_text()),args.out)
