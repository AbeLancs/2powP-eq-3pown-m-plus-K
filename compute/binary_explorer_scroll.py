"""Binary line explorer. Python 3.10+, Tk and matplotlib. Run with --test for checks."""
from fractions import Fraction as F
from math import comb, ceil
from dataclasses import dataclass
import colorsys
import csv
import sys

EXP_BASE = 3
DOT_RADIUS = 5
LINE_WIDTH = 1.9
LIMIT = 1200   # Maximum displayed generators. Choose a single weight to narrow the set.
PAGE = 100

def gradient(n):
    return 3**n    # For fractional slopes use e.g. F(n, 3), not n/3.

def setGradient(fn):
    """Call before launching the window, e.g. setGradient(lambda n: F(n, 3))."""
    global gradient
    gradient = fn

def rational(v):
    if isinstance(v, float):
        raise TypeError("Use Fraction or a decimal string instead of a float.")
    return F(v)

@dataclass(frozen=True)
class Line:
    z: int
    k: int
    n: int
    m: F
    b: F

def make_line(pos, base, slope):
    z = sum(1 << i for i in pos)
    b = sum(base**j * (1 << i) for j, i in enumerate(pos))
    return Line(z, pos[0], len(pos), slope, b)

def positions(k, n, rank):
    pos = [k]
    need = n-1
    for i in reversed(range(k)):
        if not need:
            break
        block = comb(i, need)
        if rank >= block:
            pos.append(i)
            need -= 1
            rank -= block
    return pos

def cap(k, alpha):
    return min(k+1, ceil(rational(alpha)*k)+1)

def family(k, alpha, weight=None):
    maximum = cap(k, alpha)
    if weight is not None and not 1 <= weight <= maximum:
        raise ValueError("Weight outside the admissible range")
    weights = [weight] if weight else range(1, maximum+1)
    total = sum(comb(k,n-1) for n in weights)
    rows = []
    for n in weights:
        count = comb(k,n-1)
        size = count if total <= LIMIT else min(count,max(2,LIMIT//len(weights)))
        slope = rational(gradient(n))
        for j in range(size):
            rank = j*(count-1)//max(1,size-1)
            rows.append(make_line(positions(k,n,rank),rational(EXP_BASE),slope))
    return sorted(rows,key=lambda r:r.z), total

def intersections(rows,P,first=1,recompute=False):
    """Yield (level, exact positive x, line). None denotes coincidence."""
    for h in range(P,first-1,-1):
        group = []
        for r in rows:
            if recompute and (r.k > h-4 or (r.k-h)%2):
                continue
            d = (1 << h)-r.b
            if not r.m:
                if not d:
                    group.append((h,None,r))
            elif d*r.m > 0:
                group.append((h,d/r.m,r))
        yield from sorted(group,key=lambda v:v[1] or 0)

def export(path, hits, sampled):
    with open(path,'w',encoding='utf-8',newline='') as file:
        out=csv.writer(file)
        out.writerow('h power y x z k n intercept slope integer_x sampled'.split())
        for h,x,r in hits:
            out.writerow([h,f'2^{h}',1<<h,'All positive x' if x is None else x,
                          r.z,r.k,r.n,r.b,r.m,'coincident' if x is None else x.denominator==1,sampled])

def colours(rows):
    hues=[0,212,165,20,271,342,191,80,38]
    result={}
    for n in {r.n for r in rows}:
        group=sorted((r for r in rows if r.n==n),key=lambda r:r.b)
        hue=hues[n] if n<len(hues) else (137*n+65)%360
        for i,r in enumerate(group):
            t=i/(len(group)-1) if len(group)>1 else .45
            result[r]=colorsys.hls_to_rgb(hue/360,.26+.29*t,.85)
    return result

def plot(ax, rows, selected, probe, hits, first, P, axes, full, radius, limits=None):
    # Only the drawing layer converts exact coordinates to floats.
    from matplotlib.collections import LineCollection
    import numpy as np
    ax.clear()
    lx,ly=axes in (2,3),axes!=0
    if lx: ax.set_xscale('log',base=10 if axes==3 else 2)
    if ly: ax.set_yscale('log',base=2)
    peak=max(r.b for r in rows)
    xmax=max(2,1.4*float(probe),1.7*float(peak)/max(1,max(abs(float(r.m)) for r in rows)))
    ymax=1.09*max(2,max(float(r.b)+max(0,float(r.m))*max(float(probe),.68*xmax) for r in rows))
    if full:
        xmax=max(2,1.1*float(probe),1.06*max((float(x) for _,x,_ in hits if x),default=0))
        ymax=1.08*max(1<<P,max(float(r.b+max(0,r.m)*probe) for r in rows))
    left,right,bottom,top=limits or (int(lx),xmax,int(ly),ymax)
    ax.set(xlim=(left,right),ylim=(bottom,top),xlabel='x',ylabel='y')
    ax.grid(color='#e2e8ed',linewidth=.65)
    ax.set_axisbelow(True)
    for spine in ax.spines.values(): spine.set_color('#bccbd4')
    xx=np.geomspace(left,right,320) if lx else np.linspace(left,right,320 if ly else 2)
    colors=colours(rows)
    def segment(r):
        y=float(r.m)*xx+float(r.b)
        if ly: y[y<=0]=np.nan
        return np.column_stack((xx,y))
    seen=set()
    lines=[]
    for r in rows:
        key=(r.m,r.b)
        if key not in seen:
            seen.add(key)
            lines.append(r)
    collection=LineCollection([segment(r) for r in lines],colors=[colors[r] for r in lines],
        linewidths=LINE_WIDTH,alpha=max(.28,min(.97,35/len(lines))),picker=4)
    ax.add_collection(collection)
    highlight,=ax.plot(*segment(selected).T,color=colors[selected],lw=LINE_WIDTH+1.3)
    identity,=ax.plot(xx,xx,'--',color='#283a4b',lw=1.3,label='y = x')
    # Horizontal guides span the axes. Let the renderer clip off-screen points.
    for h in range(first,P+1):
        ax.axhline(float(1<<h),color='#cc602a',alpha=.65,linestyle='dashed',
                   linewidth=1,label='y = 2^h' if h==first else None)
    pts={(float(x),float(1<<h)) for h,x,r in hits if x and x.denominator==1}

    def resample(axis):
        nonlocal xx
        a,b=axis.get_xlim()
        xx=np.geomspace(a,b,320) if lx else np.linspace(a,b,320 if ly else 2)
        collection.set_segments([segment(r) for r in lines])
        highlight.set_data(*segment(selected).T)
        identity.set_data(xx,xx)

    ax.callbacks.connect('xlim_changed',resample)
    if pts:
        ax.scatter(*zip(*pts),s=(radius*1.6)**2,color='#ac174d',edgecolor='white',
                   linewidth=.8,zorder=6,label='Integer x')
    ax.axvline(float(probe),ls=':',color='#7f408d')
    y=selected.b+selected.m*probe
    if y>=int(ly):
        ax.scatter([float(probe)],[float(y)],s=(radius*2.2)**2,facecolors='none',
                   edgecolors='#522462',linewidths=1.6,zorder=7)
    ax.legend(loc='upper right',fontsize=8,ncol=3)
    return collection,lines

def wheel_zoom(event, ax):
    """Zoom about the cursor in the current axis scales."""
    import math
    if event.inaxes is not ax or not event.step:
        return
    factor=1.25**(-max(-4,min(4,event.step)))
    bounds=[]
    for axis,value in ((ax.xaxis,event.xdata),(ax.yaxis,event.ydata)):
        if value is None:
            return
        a,b=axis.get_view_interval()
        logarithmic=axis.get_scale()=='log'
        if logarithmic:
            if min(a,b,value)<=0:
                return
            a,b,value=map(math.log,(a,b,value))
        lo=value+(a-value)*factor
        hi=value+(b-value)*factor
        if lo<0:
            hi-=lo
            lo=0
        if hi-lo<=max(1,abs(hi))*1e-13 or hi>(350 if logarithmic else 1e152):
            return
        bounds.append((math.exp(lo),math.exp(hi)) if logarithmic else (lo,hi))
    toolbar=getattr(event.canvas,'toolbar',None)
    if toolbar and not toolbar._nav_stack():
        toolbar.push_current()
    ax.set_xlim(*bounds[0])
    ax.set_ylim(*bounds[1])
    if toolbar:
        toolbar.push_current()
    event.canvas.draw_idle()

def launch():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
    from types import SimpleNamespace
    root=tk.Tk()
    root.title('Binary line explorer')
    root.geometry(f'{min(1190,root.winfo_screenwidth()-40)}x{min(900,root.winfo_screenheight()-70)}')
    state=SimpleNamespace(page=0)
    def bar():
        frame=ttk.Frame(root,padding=(10,4))
        frame.pack(fill='x')
        return frame
    def label(parent,text):
        obj=ttk.Label(parent,text=text)
        obj.pack(side='left',padx=5)
        return obj
    def button(parent,text,fn):
        ttk.Button(parent,text=text,command=fn).pack(side='left',padx=2)
    def field(parent,title,values,initial,width=6):
        label(parent,title)
        if values is None:
            obj=ttk.Entry(parent,width=width)
            obj.insert(0,initial)
        else:
            obj=ttk.Combobox(parent,values=list(values),width=width,state='readonly')
            obj.set(initial)
        obj.pack(side='left',padx=3)
        return obj
    top=bar()
    p=field(top,'P',range(5,101),100)
    k=field(top,'k',[4],4)
    n=field(top,'n',['All'],'All')
    x=field(top,'x',None,'8',24)
    alpha=field(top,'α',None,'0.54',7)
    button(top,'Apply',lambda:refresh())
    eq=ttk.Label(root,padding=(15,6),background='#e6f4f3',foreground='#103c42',wraplength=980)
    eq.pack(fill='x')
    opts=bar()
    pick=field(opts,'z',[],0,30)
    scale=field(opts,'Axes',['Linear','Linear x / log₂ y','Log₂ / log₂','Log₁₀ x / log₂ y'],'Linear',18)
    view=field(opts,'View',['Line detail','Full range'],'Line detail',12)
    label(opts,'Dot size')
    radius=tk.IntVar(value=DOT_RADIUS)
    tk.Spinbox(opts,from_=1,to=12,width=3,state='readonly',textvariable=radius,
               command=lambda:draw(True)).pack(side='left')
    controls=bar()
    mode=field(controls,'Levels',['Fixed family at P','Recompute at h'],'Fixed family at P',18)
    start=field(controls,'From h',range(1,101),1)
    status=label(controls,'')
    fig=Figure(figsize=(10,4),dpi=100)
    fig.subplots_adjust(left=.09,bottom=.17,right=.98,top=.91)
    ax=fig.add_subplot()
    canvas=FigureCanvasTkAgg(fig,master=root)
    tools=bar()
    toolbar=NavigationToolbar2Tk(canvas,tools,pack_toolbar=False)
    toolbar.pack(side='left')
    button(tools,'Fit',lambda:draw())
    frame=ttk.Frame(root)
    frame.pack(side='bottom',fill='x',padx=10,pady=5)
    columns=('h','y = 2^h','x','z','k','n','Intercept','Slope')
    table=ttk.Treeview(frame,columns=columns,show='headings',height=6)
    for col,width in zip(columns,[45,86,240,224,45,45,230,90]):
        table.heading(col,text=col)
        table.column(col,width=width,minwidth=width//2,anchor='e')
    for orient,side,fill,cmd in [('vertical','right','y',table.yview),('horizontal','bottom','x',table.xview)]:
        scroll=ttk.Scrollbar(frame,orient=orient,command=cmd)
        scroll.pack(side=side,fill=fill)
        table.configure(**{fill+'scrollcommand':scroll.set})
    table.pack(fill='both',expand=True)
    footer=ttk.Frame(root,padding=(10,3))
    footer.pack(side='bottom',fill='x')
    only=tk.BooleanVar(value=True)
    ttk.Checkbutton(footer,text='Positive integer x only',variable=only,command=lambda:show(0)).pack(side='left')
    button(footer,'Previous',lambda:show(state.page-1))
    page=label(footer,'')
    button(footer,'Next',lambda:show(state.page+1))
    button(footer,'Export CSV',lambda:save())
    canvas.get_tk_widget().pack(fill='both',expand=True)
    def save():
        path=filedialog.asksaveasfilename(defaultextension='.csv',initialfile=f'intersections-P{state.P}.csv')
        if path:
            try: export(path,state.shown,state.sampled)
            except OSError as exc: messagebox.showerror('Export failed',str(exc))
    def show(index):
        state.shown=state.integral if only.get() else state.hits
        pages=max(1,ceil(len(state.shown)/PAGE))
        state.page=max(0,min(pages-1,index))
        page.config(text=f'{state.page+1} / {pages}   ·   {len(state.shown):,} rows')
        table.delete(*table.get_children())
        offset=PAGE*state.page
        for i,(h,v,r) in enumerate(state.shown[offset:offset+PAGE],offset):
            table.insert('','end',iid=str(i),values=(h,f'2^{h}',str(v) if v else 'All positive x',
                str(r.z),r.k,r.n,str(r.b),str(r.m)))
    def draw(keep=False):
        r=state.lookup[int(pick.get())]
        v=state.probe
        if scale.current() in (2,3) and v<1: scale.current(1)
        eq.config(text=f'f({r.n}) = {r.m}     ·     y({v}) = {r.m} × {v} + {r.b} = {r.m*v+r.b}\n'
                       f'z = {r.z:b}₂     ·     k = {r.k}     ·     n = {r.n}     ·     e = {EXP_BASE}')
        limits=ax.axis() if keep else None
        state.collection,state.lines=plot(ax,state.rows,r,v,state.hits,state.first,state.P,
                                          scale.current(),view.current()==1,radius.get(),limits)
        if not keep: toolbar.update()
        canvas.draw_idle()
    def refresh(event=None):
        try:
            A=F(alpha.get())
            probe=F(x.get())
            if not 0<=A<=1 or not 0<=probe<=10**150:
                raise ValueError('Require 0 ≤ α ≤ 1 and 0 ≤ x ≤ 10^150.')
        except (ValueError,ZeroDivisionError) as err:
            messagebox.showerror('Check x and α',str(err))
            return
        P=int(p.get())
        ks=list(range(P%2,P-3,2))
        K=min(ks,key=lambda i:abs(i-int(k.get())))
        k.configure(values=ks)
        k.set(K)
        N=cap(K,A)
        n.configure(values=['All']+list(range(1,N+1)))
        if n.get()!='All' and int(n.get())>N: n.set('All')
        start.configure(values=list(range(1,P+1)))
        if int(start.get())>P: start.set(1)
        state.first=int(start.get())
        state.probe,state.P=probe,P
        state.rows,total=family(K,A,None if n.get()=='All' else int(n.get()))
        state.lookup={r.z:r for r in state.rows}
        selected=int(pick.get())
        pick.configure(values=list(map(str,state.lookup)))
        pick.set(selected if selected in state.lookup else state.rows[0].z)
        state.sampled=total>len(state.rows)
        state.hits=list(intersections(state.rows,P,state.first,mode.current()==1))
        state.integral=[c for c in state.hits if c[1] is None or c[1].denominator==1]
        pts={(h,v) for h,v,r in state.integral if v is not None}
        prefix=f'SAMPLE {len(state.rows):,} of {total:,}' if state.sampled else f'{total:,} generators'
        status.config(text=f'{prefix}   ·   {len(pts):,} integer points',foreground='#9a3800' if state.sampled else '#16554f')
        show(0)
        draw()
    def choose(event):
        if event.artist is state.collection and len(event.ind) and not toolbar.mode:
            pick.set(state.lines[event.ind[0]].z)
            draw(True)
    def inspect(event=None):
        if table.selection():
            _,value,r=state.shown[int(table.selection()[0])]
            pick.set(r.z)
            if value is not None:
                state.probe=value
                x.delete(0,'end')
                x.insert(0,str(value))
            draw()
    for obj in [p,k,n,start,mode]: obj.bind('<<ComboboxSelected>>',refresh)
    for obj in [x,alpha]: obj.bind('<Return>',refresh)
    for obj in [view,scale,pick]: obj.bind('<<ComboboxSelected>>',lambda event:draw())
    table.bind('<<TreeviewSelect>>',inspect)
    canvas.mpl_connect('pick_event',choose)
    canvas.mpl_connect('scroll_event',lambda event:wheel_zoom(event,ax))
    refresh()
    root.mainloop()

def self_test():
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    rows,total=family(4,'0.54')
    hits=list(intersections(rows,100))
    ints=[(h,x,r) for h,x,r in hits if x.denominator==1]
    assert total==15 and len(ints)==905
    for h,x,r in hits:
        assert r.m*x+r.b==1<<h and x>0
    assert (100,F(2**99-8),rows[0]) in ints
    assert all(h>=8 and h%2==0 for h,x,r in intersections(rows,100,1,True))
    assert make_line([5,2,0],2,F(6)).b==44
    for k in range(11):
        group,count=family(k,1)
        assert [r.z for r in group]==list(range(1<<k,2<<k))
    big,size=family(96,1)
    assert size==2**96 and big[-1].z==2**97-1 and len({r.n for r in big})==97
    assert big[-1].b==97*2**96
    assert list(intersections([Line(1,0,1,F(0),F(8))],4))==[(3,None,Line(1,0,1,F(0),F(8)))]
    setGradient(lambda n:F(n,3))
    small,_=family(0,1)
    assert next(intersections(small,100))[1]==3*(2**100-1)
    fig=Figure(figsize=(9,4))
    canvas=FigureCanvasAgg(fig)
    ax=fig.add_subplot()
    for axes in range(4):
        for full in (True,False):
            plot(ax,rows,rows[0],F(8),hits,1,100,axes,full,5)
            canvas.draw()
    from types import SimpleNamespace
    for mode in range(4):
        coll,_=plot(ax,rows,rows[0],F(8),hits,1,100,mode,False,5)
        ax.set_xlim(20,120)
        ax.set_ylim(10,300)
        assert all(abs(seg[-1,0]-120)<1e-8 for seg in coll.get_segments())
        assert any(tuple(pair)==(120,256) for pair in ax.collections[1].get_offsets())
        event=SimpleNamespace(inaxes=ax,canvas=canvas,xdata=50,ydata=80,step=-1)
        wheel_zoom(event,ax)
        assert ax.get_xlim()[1]>120
        event.step=1
        wheel_zoom(event,ax)
        assert abs(ax.get_xlim()[1]-120)<1e-8
    print('Passed: 905 default integer hits, exact rational slopes, 97-bit generators and eight plot views and pan/zoom checks.')

if __name__=='__main__':
    if '--test' in sys.argv:
        self_test()
    else:
        launch()
