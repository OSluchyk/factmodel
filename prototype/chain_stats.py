"""Per table, identifier column and (start, end) pair: the counts every rule needs. Read only."""
import duckdb,json,sys,os,time
n,path,dest=sys.argv[1:4]  # name, file.duckdb, folder of the result
c=duckdb.connect(path,read_only=True); c.execute('set threads=2'); t0=time.time(); out=[]; nq=0
def cls(t):
    t=t.upper()
    if 'INT' in t: return 'integer'
    if t.startswith('VARCHAR'): return 'text'
    if t=='DATE': return 'date'
    if t.startswith('TIMESTAMP'): return 'timestamp'
    if t.startswith('DECIMAL'): return 'decimal'
for t in [r[0] for r in c.execute("select table_name from duckdb_tables() order by 1").fetchall()]:
    cols=[(a,cls(b)) for a,b in c.execute("select column_name,data_type from duckdb_columns() where table_name=? order by column_index",[t]).fetchall() if cls(b)]
    dates=[a for a,k in cols if k in('date','timestamp')]
    if len(dates)<2: continue
    r=c.execute('select count(*),'+','.join(f'count("{a}"),count(distinct "{a}")' for a,_ in cols)+f' from "{t}"').fetchone(); rows=r[0]
    if not rows: continue
    st={a:(r[1+2*i],r[2+2*i],k) for i,(a,k) in enumerate(cols)}
    pr={}
    prs=[(s,e) for s in dates for e in dates if s!=e and st[s][2]==st[e][2]]
    if prs:
        r=c.execute('select '+','.join(f'count(*) filter("{s}">"{e}"),count(*) filter("{s}"<"{e}"),count(*) filter("{s}" is not null and "{e}" is not null)' for s,e in prs)+f' from "{t}"').fetchone()
        pr={p:r[3*i:3*i+3] for i,p in enumerate(prs)}
    sk=[a for a,(nn,d,k) in st.items() if nn==rows==d and k in('integer','text')]
    for a,(nn,d,k) in st.items():
        if k not in('integer','text') or nn==0 or d>=nn: continue
        for s in dates:
            es=[e for (x,e) in pr if x==s]
            if not es: continue
            q=f'with w as (select *,lead("{s}") over(partition by "{a}" order by "{s}") nx from "{t}" where "{a}" is not null and "{s}" is not null) select count(nx),count(*) filter(nx="{s}"),count(distinct "{a}") filter(nx is not null),'+','.join(f'''count(*) filter("{e}">"{s}" and nx="{e}"),count(*) filter("{e}">"{s}" and (nx="{e}"+interval 1 day or (nx>"{e}" and nx<="{e}"+interval 1 second))),count(*) filter("{e}">="{s}" and nx>="{e}"),count(*) filter(nx<"{e}"),count(*) filter(nx is not null and "{e}" is null),count(*) filter(nx is null and "{e}" is null)''' for e in es)+' from w'
            x=c.execute(q).fetchone(); nq+=1
            for i,e in enumerate(es):
                y=x[3+6*i:9+6*i]; rev,fwd,both=pr[(s,e)]
                out.append(dict(db=n,t=t,rows=rows,c=a,k=k,nn=nn,d=d,s=s,e=e,s_nn=st[s][0],s_d=st[s][1],e_nn=st[e][0],rev=rev,fwd=fwd,both=both,succ=x[0],tie=x[1],ids2=x[2],eq=y[0],nxt=y[1],nolap=y[2],over=y[3],open_mid=y[4],open_end=y[5],sk=sk))
os.makedirs(dest,exist_ok=True); json.dump(out,open(f'{dest}/{n}.json','w')); print(n,len(out),nq,'window queries',round(time.time()-t0,1),'s')
