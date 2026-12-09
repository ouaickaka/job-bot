import json, sqlite3, collections, re
from pathlib import Path
import truststore; truststore.inject_into_ssl()
import requests
KEY=(Path.home()/".config/job-bot/openrouter").read_text().strip()
from screen import PROFILE
db=sqlite3.connect("data/jobs.db"); db.row_factory=sqlite3.Row
rows=db.execute("select title,company,description from jobs where status in ('filtered:jev_poor_fit','filtered:jev_redflag') and length(description)>300").fetchall()
out=[]; cost=0
for r in rows:
    body={"model":"cloudflare/clairic","provider":{"data_collection":"deny"},
          "fields":{"missing":{"type":"list","instructions":"List the specific skills, technologies, qualifications or experience the job REQUIRES that the candidate does NOT have. Short noun phrases (2-5 words) each, e.g. 'Kubernetes', 'PhD in ML', 'model fine-tuning', '5+ years software engineering'. Only include true gaps versus the candidate profile."}},
          "state":{"candidate":PROFILE,"job_title":r["title"],"advert":r["description"][:5000]}}
    try:
        j=requests.post("https://openrouter.ai/api/alpha/extractions",json=body,headers={"Authorization":f"Bearer {KEY}"},timeout=60).json()
        miss=j["answers"]["missing"]["value"] or []; cost+=j.get("usage",{}).get("cost",0)
    except Exception as e:
        print("err",r["title"],str(e)[:80]); continue
    out.append({"title":r["title"],"company":r["company"],"missing":miss})
json.dump(out,open("data/gaps.json","w"),indent=1)
print("jobs",len(out),"cost $%.4f"%cost)
