"""Compare old full-document reads with the report's new windowed reads on local synthetic Mongo."""
import json
import os
import time
import tracemalloc
from datetime import date, timedelta
from urllib.parse import urlsplit
from pymongo import MongoClient
uri = os.environ['CERT_MONGO_URL']
assert urlsplit(uri).hostname in {'127.0.0.1', 'localhost', '::1'}
client = MongoClient(uri)
name = 'gestionale_cert_report_benchmark'
collection = client[name].vendite
try:
    for size in (5000, 50000, 100000):
        collection.delete_many({})
        end = date(2026, 11, 19)
        for offset in range(0, size, 1000):
            collection.insert_many([{'data': (end-timedelta(days=i%730)).isoformat(), 'codice': f'P{i%250}', 'descrizione': 'Synthetic product', 'importo': 5.1, 'quantita': 1} for i in range(offset, min(size, offset+1000))])
        collection.create_index('data')
        def measure(function):
            tracemalloc.start(); start=time.perf_counter()
            result=function(); seconds=time.perf_counter()-start
            _,peak=tracemalloc.get_traced_memory(); tracemalloc.stop()
            return result, {'seconds': round(seconds,3), 'peak_mib':round(peak/1024**2,2)}
        def old():
            rows=list(collection.find({}, {'_id':0}))
            last=max(row['data'] for row in rows)
            start=(date.fromisoformat(last)-timedelta(days=59)).isoformat()
            return sum(row['quantita'] for row in rows if start<=row['data']<=last)
        def new():
            last=max(row['data'] for row in collection.find({}, {'_id':0,'data':1}))
            start=(date.fromisoformat(last)-timedelta(days=59)).isoformat()
            query={'$or':[{'data':{'$gte':start,'$lt':(date.fromisoformat(last)+timedelta(days=1)).isoformat()}},{'data':{'$not':{'$regex':r'^\d{4}-\d{2}-\d{2}'}}}]}
            rows=list(collection.find(query, {'_id':0}))
            return sum(row['quantita'] for row in rows)
        before,before_stats=measure(old); after,after_stats=measure(new)
        assert before==after
        print(json.dumps({'sales':size,'selected':after,'before':before_stats,'after':after_stats}),flush=True)
finally:
    client.drop_database(name);client.close()
