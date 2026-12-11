"""Summarize request and state logs and draw reproducible PNG charts."""
import argparse
import csv
import json
import math
from collections import Counter
from pathlib import Path
from statistics import mean, pstdev

from PIL import Image, ImageDraw, ImageFont

NAMES = {'stable':'Стабильная сеть','churn':'Периодические уходы','mass':'Массовый отказ'}
METRICS = {'hops':'Хопы успешного поиска','ms':'Задержка успешного поиска, мс',
           'messages':'Сообщения на успешный поиск','success':'Успешные запросы, %',
           'entries':'Записи на активный узел','maintenance':'Служебные сообщения / узел / с'}
COLORS = {'CAN':'#21618c','ping-pong':'#a44b17'}


def read(path):
    with path.open(newline='') as stream:
        return list(csv.DictReader(stream))


def stats(values):
    return [mean(values),pstdev(values)] if values else [None,None]


def summarize(rows, states):
    good = [r for r in rows if r['ok']=='True']
    active = sum(int(s['active']) for s in states)
    entries = sum(int(s['entries']) for s in states)/active
    return dict(
        **{k:stats([int(r[k]) for r in good]) for k in ('hops','ms','messages')},
        entries=[entries,math.sqrt(max(0,sum(int(s['entries_squared'])
                 for s in states)/active-entries**2))],
        maintenance=stats([int(s['maintenance'])/int(s['active']) for s in states]),
        success=stats([100*(r['ok']=='True') for r in rows]),
        attempted=len(rows), successful=len(good),
        maintenance_total=sum(int(s['maintenance']) for s in states),
        overall_messages_per_success=(sum(int(r['messages']) for r in rows)/len(good)
                                      if good else None),
        all_latency=stats([int(r['ms']) for r in rows]),
        hop_distribution=sorted(Counter(int(r['hops']) for r in good).items()))


def chart(path, title, panels, font_path):
    image = Image.new('RGB',(1400, 100+360*((len(panels)+1)//2)), 'white')
    d = ImageDraw.Draw(image)
    def label(x,y,text,size=24,color='#202020'):
        d.text((x,y),str(text),font=ImageFont.truetype(font_path,size),fill=color)
    label(45,12,title,34)
    for i,(name,color) in enumerate(COLORS.items()):
        x=990+i*175
        d.line((x,78,x+38,78),fill=color,width=5)
        label(x+48,62,name)
    for i,(name,xlabel,series,bands) in enumerate(panels):
        x0=90+(i%2)*700
        y0=155+(i//2)*360
        width,height=550,230
        label(x0,y0-42,name,25)
        bars=xlabel.startswith('1 —')
        xs=[x for points in series.values() for x,_ in points]
        ys=[y for points in series.values() for _,y in points]
        if not xs:
            label(x0,y0+75,'CAN и ping-pong: не восстановились',26)
            continue
        xmin,xmax=min(xs),max(xs)
        if bars:
            xmin,xmax=0.5,3.5
        low=90 if not bars and 'Успешные' in name and min(ys,default=0)>=90 else 0
        high=100 if 'Успешные' in name else max(max(ys,default=0)*1.12,1)
        def xp(x): return x0+(x-xmin)*width/(xmax-xmin or 1)
        def yp(y): return y0+height-(y-low)*height/(high-low)
        for start,stop in bands:
            if stop>xmin and start<xmax:
                d.rectangle((xp(max(xmin,start)),y0,xp(min(xmax,stop)),y0+height),fill='#eeeeee')
        for k in range(5):
            y=low+(high-low)*k/4
            d.line((x0,yp(y),x0+width,yp(y)),fill='#dddddd',width=2)
            label(x0-75,yp(y)-12,f'{y:.3g}',21)
            x=xmin+(xmax-xmin)*k/4
            if not bars:
                label(xp(x)-14,y0+height+6,f'{x:.3g}',21)
        if bars:
            for x in (1,2,3):
                label(xp(x)-8,y0+height+5,x,21)
        for alg,points in series.items():
            coords=[(xp(x),yp(y)) for x,y in points]
            if bars:
                offset=-24 if alg=='CAN' else 24
                for x,y in coords:
                    d.rectangle((x+offset-20,y,x+offset+20,yp(0)),fill=COLORS[alg])
                continue
            if len(coords)>1:
                d.line(coords,fill=COLORS[alg],width=5)
            for x,y in coords:
                d.ellipse((x-3,y-3,x+3,y+3),fill=COLORS[alg])
        label(x0+(20 if bars else 135),y0+height+37,xlabel,22)
    image.save(path)


def analyze(config, directory, font):
    lookups, state = (read(directory/f'{name}.csv') for name in ('lookups','state'))
    summary, timeline, recovery = {}, {}, {}
    step=config['window_s']
    for scenario,waves in config['scenarios'].items():
        summary[scenario],timeline[scenario],recovery[scenario]={},{},{}
        for algo in COLORS:
            rows=[r for r in lookups if (r['scenario'],r['algorithm'])==(scenario,algo)]
            states=[s for s in state if (s['scenario'],s['algorithm'])==(scenario,algo)]
            assert len(rows)==config['requests']
            summary[scenario][algo]=summarize(rows,states)
            windows=[]
            for t in range(0,config['duration_s'],step):
                report=summarize([r for r in rows if t<=float(r['time_s'])<t+step],
                                 states[t:t+step])
                windows.append(dict(start=t,**{k:report[k][0] for k in METRICS}))
            timeline[scenario][algo]=windows
            records=[]
            for i,(start,stop) in enumerate(waves):
                baseline=[r for r in rows if start-30<=float(r['time_s'])<start]
                threshold=100*mean(r['ok']=='True' for r in baseline)-config['recovery_margin_pp']
                end=waves[i+1][0] if i+1<len(waves) else config['duration_s']
                count=0
                recovery_s=None
                for item in windows:
                    t=item['start']
                    if start<=t and t+step<=end:
                        count=count+1 if item['success']>=threshold else 0
                        if count==config['recovery_windows']:
                            recovery_s=t+step-start
                            break
                records.append(dict(start=start,offline_until=stop,
                                    threshold=threshold,observed_until=end,recovery_s=recovery_s))
            recovery[scenario][algo]=records
        panels=[]
        for key,title in METRICS.items():
            series={a:[(r['start'],r[key]) for r in windows if r[key] is not None]
                    for a,windows in timeline[scenario].items()}
            panels.append((title,'Начало окна, с',series,waves))
        chart(directory/f'{scenario}.png',NAMES[scenario],panels,font)
    overview=[]
    for key,title in METRICS.items():
        series={a:[(i,summary[s][a][key][0]) for i,s in enumerate(NAMES,1)]
                for a in COLORS}
        overview.append((title,'1 — без отказов, 2 — уходы, 3 — массовый отказ',series,[]))
    chart(directory/'overview.png','Средние показатели по экспериментам',overview,font)
    distributions=[]
    for scenario,algorithms in summary.items():
        series={}
        for algo,report in algorithms.items():
            histogram=dict(report['hop_distribution'])
            series[algo]=[(i,100*histogram.get(i,0)/report['successful'])
                          for i in range(max(histogram)+1)]
        distributions.append((NAMES[scenario],'Хопы, доля успешных поисков в %',series,[]))
    chart(directory/'hops.png','Распределение числа хопов, %',distributions,font)
    recovery_series={a:[(r['start'],r['recovery_s']) for r in waves
                        if r['recovery_s'] is not None]
                     for a,waves in recovery['churn'].items()}
    chart(directory/'recovery.png','Подтверждённое восстановление, с',
          [('Периодические уходы','Начало отказа, с',recovery_series,[]),
           ('При массовом отказе порог не достигнут',
            'Наблюдение с 150 до 300 с',{},[])],font)
    (directory/'summary.json').write_text(json.dumps(
        dict(summary=summary,timeline=timeline,recovery=recovery),indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=Path('config.json'))
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--font',default='DejaVuSans.ttf')
    args=parser.parse_args()
    analyze(json.loads(args.config.read_text()),args.out,args.font)
