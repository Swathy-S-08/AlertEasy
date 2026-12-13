"""alert_easy • Run from instructor-repo with python -m streamlit run alert_easy.py"""
import json,re
from pathlib import Path
import streamlit as st
st.set_page_config(page_title="alert_easy",layout="wide")
feed="https://sachet.ndma.gov.in/cap_public_website/FetchAllAlertDetails"
alerts=[{'severity': 'MEDIUM', 'identifier': 1797065551083011, 'effective_start_time': 'Sat Dec 12 17:30:00 IST 2026', 'effective_end_time': 'Sun Dec 13 17:30:00 IST 2026', 'disaster_type': 'Avalanche', 'area_description': 'Ganderbal district of Jammu and Kashmir', 'warning_message': 'Avalanche with medium danger level is likely to occur above 2400 meters over Ganderbal in next 24 hours.', 'alert_source': 'Jammu and Kashmir SDMA'}, {'severity': 'WATCH', 'identifier': 1797134965141028, 'effective_start_time': 'Sun Dec 13 09:34:00 IST 2026', 'effective_end_time': 'Sun Dec 13 12:34:00 IST 2026', 'disaster_type': 'Dense Fog', 'area_description': '12 districts of Rajasthan', 'warning_message': 'Light to Moderate Fog is very likely to occur at a few places over Alwar, Bikaner, Churu, Didwana-Kuchaman, Ganganagar, Hanumangarh, Jhunjhunu, Khairthal-Tijara, Kotputli-Behror, Nagaur, Phalodi, Sikar in next 3 hours.', 'alert_source': 'Rajasthan SDMA'}, {'severity': 'ALERT', 'identifier': 1796890884097020, 'effective_start_time': 'Thu Dec 10 13:50:00 IST 2026', 'effective_end_time': 'Thu Dec 17 13:50:00 IST 2026', 'disaster_type': 'Pre Fire', 'area_description': 'Gujarat', 'warning_message': 'Very High Forest Fire Risk is likely to occur over forest area near you, in next 7 days.', 'alert_source': 'FSI'}, {'severity': 'LOW', 'identifier': 1797061127958014, 'effective_start_time': 'Sat Dec 12 17:30:00 IST 2026', 'effective_end_time': 'Sun Dec 13 17:30:00 IST 2026', 'disaster_type': 'Avalanche', 'area_description': 'Lahul and Spiti district of Himachal Pradesh', 'warning_message': 'Avalanche with low danger level is likely to occur above 2700 metres over Lahul and Spiti in next 24 hours.', 'alert_source': 'Himachal Pradesh SDMA'}, {'severity': 'LOW', 'identifier': 1797061234435009, 'effective_start_time': 'Sat Dec 12 17:30:00 IST 2026', 'effective_end_time': 'Sun Dec 13 17:30:00 IST 2026', 'disaster_type': 'Avalanche', 'area_description': '4 districts of Uttarakhand', 'warning_message': 'Avalanche with low danger level is likely to occur above 2700 metres over Chamoli, Pithoragarh, Rudraprayag, Uttarkashi in next 24 hours.', 'alert_source': 'Uttarakhand SDMA'}, {'severity': 'LOW', 'identifier': 1797065550782011, 'effective_start_time': 'Sat Dec 12 17:30:00 IST 2026', 'effective_end_time': 'Sun Dec 13 17:30:00 IST 2026', 'disaster_type': 'Avalanche', 'area_description': 'Kishtwar,Poonch districts of Jammu and Kashmir', 'warning_message': 'Avalanche with low danger level is likely to occur above 2500 meters over Kishtwar, Poonch in next 24 hours.', 'alert_source': 'Jammu and Kashmir SDMA'}, {'severity': 'MEDIUM', 'identifier': 1797065551034011, 'effective_start_time': 'Sat Dec 12 17:30:00 IST 2026', 'effective_end_time': 'Sun Dec 13 17:30:00 IST 2026', 'disaster_type': 'Avalanche', 'area_description': 'Bandipora,Baramulla,Kupwara districts of Jammu and Kashmir', 'warning_message': 'Avalanche with medium danger level is likely to occur above 2500 meters over Bandipora, Baramulla, Kupwara in next 24 hours.', 'alert_source': 'Jammu and Kashmir SDMA'}, {'severity': 'MEDIUM', 'identifier': 1797065752586040, 'effective_start_time': 'Sat Dec 12 17:30:00 IST 2026', 'effective_end_time': 'Sun Dec 13 17:30:00 IST 2026', 'disaster_type': 'Avalanche', 'area_description': 'Kargil district of Ladakh', 'warning_message': 'Avalanche with medium danger level is likely to occur above 3000 meters over Kargil in next 24 hours.', 'alert_source': 'DGRE Chandigarh'}, {'severity': 'MEDIUM', 'identifier': 1797065753009040, 'effective_start_time': 'Sat Dec 12 17:30:00 IST 2026', 'effective_end_time': 'Sun Dec 13 17:30:00 IST 2026', 'disaster_type': 'Avalanche', 'area_description': 'Leh Ladakh district of Ladakh', 'warning_message': 'Avalanche with medium danger level is likely to occur above 4200 meters over Leh Ladakh in next 24 hours.', 'alert_source': 'Ladakh SDMA'}, {'severity': 'ALERT', 'identifier': 1796890884189029, 'effective_start_time': 'Thu Dec 10 13:50:00 IST 2026', 'effective_end_time': 'Thu Dec 17 13:50:00 IST 2026', 'disaster_type': 'Pre Fire', 'area_description': 'Maharashtra', 'warning_message': 'Very High Forest Fire Risk is likely to occur over forest area near you, in next 7 days.', 'alert_source': 'FSI'}]
languages=["English","हिन्दी","മലയാളം"]
def rewrite(a):
    msg=a["warning_message"]
    if msg.startswith("Avalanche"):
        level,height,places=re.fullmatch(r"Avalanche with (low|medium) danger level is likely to occur above (\d+) met\w+ over (.+) in next 24 hours\.",msg).groups()
        en,hi,ml=("Low","कम","കുറവ്") if level=="low" else ("Medium","मध्यम","മിതം")
        return places, [f"An avalanche is likely above {height} metres in the next 24 hours. Danger level is {level}.",
        f"अगले 24 घंटों में {height} मीटर से ऊपर हिमस्खलन की संभावना है। खतरे का स्तर {hi} है।",
        f"അടുത്ത 24 മണിക്കൂറിൽ {height} മീറ്ററിന് മുകളിൽ ഹിമപാതത്തിന് സാധ്യതയുണ്ട്. അപകടനില {ml}."]
    if msg.startswith("Light"):
        return msg.split("over ")[1].split(" in next")[0],["Light to moderate fog is very likely in a few places in the next 3 hours.",
        "अगले 3 घंटों में कुछ जगहों पर हल्का से मध्यम कोहरा छाने की बहुत अधिक संभावना है।",
        "അടുത്ത 3 മണിക്കൂറിൽ ചിലയിടങ്ങളിൽ നേരിയതോ മിതമായതോ ആയ മൂടൽമഞ്ഞിന് വളരെ ഉയർന്ന സാധ്യതയുണ്ട്."]
    assert msg.startswith("Very High Forest Fire Risk")
    return "",["Nearby forests are likely to face a very high fire risk in the next 7 days.",
    "अगले 7 दिनों में पास के जंगलों में आग लगने का खतरा बहुत अधिक होने की संभावना है।",
    "അടുത്ത 7 ദിവസങ്ങളിൽ സമീപത്തെ വനങ്ങളിൽ തീപിടിത്ത സാധ്യത വളരെ ഉയർന്നതാകാൻ ഇടയുണ്ട്."]

@st.cache_resource
def build_index():
    from src.common.vector_store import HandbookVectorStore
    folder=Path(__file__).resolve().parent/".alert_easy"
    docs=folder/"sources"
    docs.mkdir(parents=True,exist_ok=True)
    for a in alerts:
        (docs/f"{a['identifier']}.md").write_text(str(a["identifier"])+" "+a["warning_message"],encoding="utf8")
    store=HandbookVectorStore(persist_directory=str(folder/"chroma"))
    store.load_handbook_dir(str(docs))
    return store

def generate(a,lang):
    from dotenv import load_dotenv
    load_dotenv()
    from src.common.helper import ask_groq
    hits=build_index().search_texts(a["warning_message"],10)
    match=next(t for t in hits if str(a["identifier"]) in t and a["warning_message"] in t)
    return ask_groq(f"""Rewrite this warning in simple {lang}. Return only the message. Omit the ID and all place names because they are displayed separately. Preserve every instruction, qualifier, risk level, elevation and duration. Keep all numbers as ASCII digits. Never add advice. Source: {match}""").strip()

s=st.session_state
s.setdefault("records",{})
s.setdefault("history",[])
s.setdefault("outbox",{})
for n,a in enumerate(alerts):
    for j,d in enumerate(rewrite(a)[1]):
        s.records.setdefault(f"{n}-{j}",dict(text=d,approved=False))
with st.sidebar:
    st.title("alert_easy")
    st.caption("NDMA Sachet • December 2026 snapshot")
    n=st.radio("Review queue",range(10),format_func=lambda k:f"{k+1:02}  {alerts[k]['area_description']}")
    st.link_button("Open Sachet","https://sachet.ndma.gov.in/")
    st.download_button("Export session",json.dumps(dict(feed=feed,sources=alerts,history=s.history,simulations=s.outbox),ensure_ascii=False,indent=2).encode(),"review.json")
    st.caption("Export before refreshing. Reviews are session-only.")
a=alerts[n]
places,drafts=rewrite(a)
locked="\n".join(filter(None,[a["area_description"],places,a["effective_start_time"]+" → "+a["effective_end_time"]]))
st.caption("ARCHIVE ONLY   /   SIMULATED DELIVERY")
st.title(a["disaster_type"]+" · "+a["severity"])
first={}
for h in s.history:
    first.setdefault(h["key"],h)
tr=[v for v in first.values() if v["language"]!="English"]
c,d,e=st.columns(3)
c.metric("Approved drafts",f"{sum(r['approved'] for r in s.records.values())} / 30")
d.metric("Translations accurate on first review",f"{sum(v['accurate'] for v in tr)} / {len(tr)}" if tr else "Unrated")
e.metric("First review clarity",f"{sum(v['score'] for v in first.values())/len(first):.1f} / 5" if first else "Unrated")
left,right=st.columns([1,1.3],gap="large")
with left:
    st.subheader("Official warning")
    st.caption(f"{a['alert_source']} • {a['identifier']}")
    st.write(a["warning_message"])
    st.info("No explicit action instructions in this source. Check likelihood, severity, duration and any altitude threshold.")
    st.caption("Original relative times refer to the archived alert period.")
    st.link_button("View current feed",feed)
with right:
    j=st.radio("Message language",range(3),format_func=languages.__getitem__,horizontal=True)
    key=f"{n}-{j}"
    r=s.records[key]
    sent=str(n) in s.outbox
    st.caption("Locked location and validity • Included with every draft")
    st.text(locked)
    if st.button("Try instructor RAG + Groq",disabled=sent):
        try:
            generated=generate(a,languages[j])
            if not generated: raise ValueError()
            r.update(text=generated,approved=False)
            s.pop("edit"+key,None)
            st.rerun()
        except Exception as exc:
            st.warning(f"{type(exc).__name__} • Check src/common, dependencies and GROQ_API_KEY. Current draft retained.")
    text=st.text_area("Draft",r["text"],key="edit"+key,disabled=sent,height=130)
    if text!=r["text"]:
        r.update(text=text,approved=False)
        st.rerun()
    valid=sorted(re.findall(r"\d+",text))==sorted(re.findall(r"\d+",drafts[j])) and bool(re.search(["[A-Za-z]","[ऀ-ॿ]","[ഀ-ൿ]"][j],text))
    if not valid: st.error("Check language and original numbers.")
    if r["approved"]: st.success("Approved by "+r["by"])
    with st.form("review"+key,clear_on_submit=True):
        by=st.text_input("Reviewer name")
        score=st.selectbox("Clarity (1 difficult · 5 very clear)",[None,1,2,3,4,5])
        ok=st.checkbox("I understand both versions and verified all facts, places, times and instructions.")
        yes=st.form_submit_button("Approve",disabled=sent or not valid)
        no=st.form_submit_button("Flag inaccurate",disabled=sent)
        if yes or no:
            if not by.strip() or not score or (yes and not ok):
                st.error("Enter name and clarity. Approval requires verification.")
            else:
                r.update(approved=yes,by=by)
                s.history.append(dict(key=key,language=languages[j],source=a["identifier"],by=by,score=score,accurate=yes,message=locked+"\n"+text))
                st.rerun()
    group=[s.records[f"{n}-{k}"] for k in range(3)]
    st.caption("  ·  ".join(languages[k]+(" ✓" if v["approved"] else " pending") for k,v in enumerate(group)))
    if st.button("Simulate send",type="primary",disabled=sent or not all(v["approved"] for v in group)):
        s.outbox[str(n)]={languages[k]:locked+"\n"+v["text"] for k,v in enumerate(group)}
        st.rerun()
    if sent: st.success("Simulation complete. No messages sent.")
