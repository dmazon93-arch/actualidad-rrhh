#!/usr/bin/env python3
"""Lee boletines y noticias oficiales y guarda los avisos elegidos.

  python actualidad.py recoger            deja en trabajo/candidatos.json lo publicado desde la última revisión
  python actualidad.py texto ID           enseña el texto oficial de un candidato
  python actualidad.py guardar            comprueba trabajo/avisos.json y lo añade a avisos/AAAA-MM.json y estado.json

Solo usa la biblioteca estándar y, para los PDF del DOGV y del BOUA, pdftotext.
"""
import html, json, re, subprocess, sys, tempfile, urllib.error, urllib.request
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

R = Path(__file__).resolve().parent
T = R / "trabajo"
MAX_DIAS = 31
TEMAS = ("Función pública", "Comunitat Valenciana", "Laboral", "Universidades", "Investigación")
FUENTES = {"BOE": "www.boe.es", "DOGV": "dogv.gva.es", "BOUA": "www.boua.ua.es", "CRUE": "www.crue.org", "AEI": "www.aei.gob.es",
           "ANECA": "www.aneca.es", "Generalitat": "comunica.gva.es"}
NORMAS = ("BOE", "DOGV", "BOUA")
# Criba amplia para lo que no son disposiciones generales: quien elige es la revisión posterior
CLAVE = re.compile(r"universi|investigador|investigación|científic|predoctoral|postdoctoral|doctorado|sexenio|acreditación|"
                   r"funci[oó]n pública|emplead[oa]s? públic|personal (?:funcionario|laboral|docente|al servicio)|retribuci|salari|n[oó]mina|"
                   r"cotizaci|contrat(?:o|os|ación) (?:de trabajo|laboral|predoctoral|temporal)|permiso|jornada|calendario laboral|días? inhábil|festiv|"
                   r"muface|clases pasivas|prevención de riesgos|igualdad|teletrabajo|empleo público", re.I)
RUIDO = re.compile(r"plan(?:es)? de estudios|convenio colectivo de la empresa|revisión salarial|extravío|título universitario oficial|"
                   r"recurso de inconstitucionalidad|farmac|sanitari|deportiv|nominativa|erasmus|matrícula", re.I)
# Ayudas: las convocatorias no interesan; las adjudicaciones, solo si la universidad figura en la resolución
AYUDA = re.compile(r"ayudas?\b|subvenci|becas?\b|contratos? (?:de personal investigador|predoctoral|postdoctoral)|proyectos? de (?:investigación|I\+D|colaboración|generación)", re.I)
CONVOCA = re.compile(r"\bconvocan?\b|bases reguladoras|se aprueba la convocatoria|convocatoria .{0,80}de concesión|convocatoria .{0,60}plazo", re.I)
ADJUDICA = re.compile(r"\bconceden?\b|de concesión de|\badjudica|\botorgan?\b|\bfinancian?\b|se resuelve|resuelve la convocatoria|resolución (?:definitiva|parcial|provisional)|beneficiari[oa]s de", re.I)
UA = re.compile(r"universi(?:dad|tat)\s+(?:de\s+|d\s*['’´]\s*)(?:alicante|alacant)", re.I)
MESES = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()


def baja(url, cab=None):
    r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (lector de boletines oficiales)", **(cab or {})})
    with urllib.request.urlopen(r, timeout=40) as x:
        return x.read()


def texto(h):
    h = re.sub(r"(?is)<(script|style|nav|footer|header)\b.*?</\1>", " ", h)
    h = re.sub(r"(?i)<(?:br|/p|/li|/h\d|/div|/tr)[^>]*>", "\n", h)
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t\r\xa0]+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h)))).strip()


def lista(x):
    return x if isinstance(x, list) else [] if x is None else [x]


def en_letra(t):
    m = re.search(r"(\d{1,2})\s+(?:de\s+)?(" + "|".join(MESES) + r")\s+(?:de\s+)?(\d{4})", t, re.I)
    return date(int(m[3]), MESES.index(m[2].lower()) + 1, int(m[1])).isoformat() if m else None


def con_barras(t):
    d, m, a = t.split("/")
    return date(int(a), int(m), int(d)).isoformat()


def dias(desde, hoy):
    d = max(date.fromisoformat(desde) + timedelta(1), hoy - timedelta(MAX_DIAS))
    while d <= hoy:
        yield d
        d += timedelta(1)


# ---------- cada fuente: (candidatos, última fecha con contenido) ----------
def boe(desde, hoy):
    L, fin = [], desde
    for d in dias(desde, hoy):
        try:
            j = json.loads(baja(f"https://www.boe.es/datosabiertos/api/boe/sumario/{d:%Y%m%d}", {"Accept": "application/json"}))
        except urllib.error.HTTPError as e:
            if e.code == 404:  # domingos, o el de hoy si aún no ha salido
                continue
            raise
        for dia in lista(j["data"]["sumario"]["diario"]):
            for s in lista(dia["seccion"]):
                if s["codigo"] not in ("1", "3", "5B"):
                    continue
                for dep in lista(s.get("departamento")):
                    its = lista(dep.get("item")) + [i for c in (dep, *lista(dep.get("texto"))) for e in lista(c.get("epigrafe")) for i in lista(e.get("item"))]
                    for i in its:
                        t = i["titulo"]
                        if s["codigo"] == "1" or CLAVE.search(t) and not RUIDO.search(t):
                            L.append({"id": i["identificador"], "fuente": "BOE", "fecha": d.isoformat(), "seccion": s["nombre"], "de": dep["nombre"], "titulo": t,
                                      "enlace": f"https://www.boe.es/diario_boe/txt.php?id={i['identificador']}"})
        fin = d.isoformat()
    return L, fin


def dogv(desde, hoy):
    L, fin = [], desde
    for d in dias(desde, hoy):
        j = json.loads(baja(f"https://dogv.gva.es/dogv-portal/dogv?date={d}&lang=es_es"))
        D = j.get("disposiciones") or []
        if not D:
            continue
        for x in D:
            s, t = (x.get("seccion") or {}).get("descripcion") or "", " ".join(x["titulo"].split())
            g = s.startswith("I. ")
            if x.get("urlPdf") and (g or s.startswith("III. ") and CLAVE.search(t) and not RUIDO.search(t)):
                L.append({"id": f"DOGV-{x['id']}", "fuente": "DOGV", "fecha": d.isoformat(), "seccion": s, "de": x.get("organismo") or "", "titulo": t,
                          "enlace": "https://dogv.gva.es/datos" + x["urlPdf"]})
        fin = d.isoformat()
    return L, fin


def boua(desde, hoy):
    h = baja("https://www.boua.ua.es/es/").decode("utf-8", "replace")
    f = next(filter(None, (en_letra(texto(x)) for x in re.findall(r"(?s)<h1>.*?</h1>", h))), None)
    if not f:
        raise ValueError("no se encuentra la fecha del boletín")
    if f <= desde:
        return [], desde
    L, sec = [], ""
    for m in re.finditer(r'(?s)<h2[^>]*>(.*?)</h2>|<p[^>]*id="acuerdo(\d+)"[^>]*>(.*?)</p>|id="acuerdo(\d+)"[^>]*>(.*?)</', h):
        if m[1] is not None:
            sec = texto(m[1])
        elif not re.match(r"Nombramientos|Concursos|Convocatoria", sec):
            i = m[2] or m[4]
            L.append({"id": f"BOUA-{i}", "fuente": "BOUA", "fecha": f, "seccion": sec, "de": "Universidad de Alicante", "titulo": texto(m[3] or m[5]),
                      "enlace": f"https://www.boua.ua.es/es/acuerdo/{i}"})
    if not re.search(r'id="acuerdo\d+"', h):
        raise ValueError("ha cambiado la página: no se encuentran los acuerdos")
    return L, f


def noticias(fuente, L, desde):
    """Desde el mismo día de la última vez, por si se publicó algo más tarde; lo ya visto lo quita recoger()."""
    if not L:
        raise ValueError("ha cambiado la página: no se encuentran noticias")
    r = []
    for f, t, u in L:
        k = re.sub(r"[^A-Za-z0-9]+", "-", urlsplit(u).path.rstrip("/").split("/")[-1] + "-" + urlsplit(u).query).strip("-")[-60:].strip("-")
        if f and f >= desde:
            r.append({"id": f"{fuente}-{k}", "fuente": fuente, "fecha": f, "seccion": "Noticias", "de": fuente, "titulo": texto(t), "enlace": u})
    return r, max([desde] + [f for f, _, _ in L if f])


def crue(desde, hoy):
    h = baja("https://www.crue.org/feed/").decode("utf-8", "replace")
    L = []
    for i in re.findall(r"(?s)<item>(.*?)</item>", h):
        g = lambda e: re.sub(r"^<!\[CDATA\[|\]\]>$", "", re.search(rf"(?s)<{e}>(.*?)</{e}>", i)[1].strip())
        L.append((parsedate_to_datetime(g("pubDate")).date().isoformat(), g("title"), g("link")))
    return noticias("CRUE", L, desde)


def aei(desde, hoy):
    h = baja("https://www.aei.gob.es/noticias").decode("utf-8", "replace")
    L = [(en_letra(a), c, urljoin("https://www.aei.gob.es/", b)) for a, b, c in
         re.findall(r'(?s)<div class="[^"]*\bdate">(.*?)</div>\s*<div class="node__title">\s*<a href="([^"]+)"[^>]*>(.*?)</a>', h)]
    return noticias("AEI", L, desde)


def aneca(desde, hoy):
    h = baja("https://www.aneca.es/noticias").decode("utf-8", "replace")
    L = [(con_barras(c), b, html.unescape(a)) for a, b, c in
         re.findall(r'(?s)<a href="(https://www\.aneca\.es/[^"]*/-/[^"]+)"[^>]*link_all.*?<h3[^>]*>(.*?)</h3>.*?<p class="date">\s*(\d+/\d+/\d{4})', h)]
    return noticias("ANECA", L, desde)


def generalitat(desde, hoy):
    h = baja("https://comunica.gva.es/es/").decode("utf-8", "replace")
    L = []
    for b in re.split(r'(?=<h3 class="titular)', h)[1:]:
        a, f = re.search(r'(?s)<a href="([^"]+)"[^>]*>(.*?)</a>', b), re.search(r'metadata-publish-date">\s*(\d+/\d+/\d{4})', b)
        if a and f:
            L.append((con_barras(f[1]), a[2], html.unescape(urljoin("https://comunica.gva.es/", a[1]))))
    r, fin = noticias("Generalitat", L, desde)
    return [x for x in r if CLAVE.search(x["titulo"])], fin


LEE = {"BOE": boe, "DOGV": dogv, "BOUA": boua, "CRUE": crue, "AEI": aei, "ANECA": aneca, "Generalitat": generalitat}


# ---------- órdenes ----------
ID_BOE, VER_BOE = re.compile(r"BOE-[AB]-20\d\d-\d{1,6}"), "https://www.boe.es/diario_boe/txt.php?id="


def lee(f, si_no):
    return json.loads(f.read_text("utf-8")) if f.exists() else si_no


def escribe(f, o):
    f.parent.mkdir(exist_ok=True)
    f.write_text(json.dumps(o, ensure_ascii=False, indent=1) + "\n", "utf-8", newline="\n")


def de_pdf(b):
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "a.pdf").write_bytes(b)
        subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(Path(d) / "a.pdf"), str(Path(d) / "a.txt")], check=True)
        return (Path(d) / "a.txt").read_text("utf-8", "replace")


def resolucion(x):
    """El texto donde se ve a quién se ha concedido. En la AEI, los PDF que enlaza la noticia."""
    b = baja(x["enlace"].replace("/diario_boe/txt.php", "/diario_boe/xml.php"))
    if b[:4] == b"%PDF":
        return de_pdf(b)
    h = b.decode("utf-8", "replace")
    pdf = [u for u in dict.fromkeys(re.findall(r'href="([^"]+\.pdf)"', h)) if re.search(r"convocatory_info|resol|conced", u, re.I)] if x["fuente"] == "AEI" else []
    u = [v for v in (urljoin(x["enlace"], v) for v in pdf[:4]) if urlsplit(v).netloc == FUENTES["AEI"]]
    if x["fuente"] == "AEI" and not u:
        raise ValueError("la noticia no enlaza la resolución")
    return "\n".join([texto(h)] + [de_pdf(baja(v)) for v in u])


def criba_ayudas(C):
    r = []
    for x in C:
        t = x["titulo"]
        if x["seccion"].startswith("I. ") or x["fuente"] == "BOUA" or not AYUDA.search(t):
            r.append(x)
        elif ADJUDICA.search(t) and not CONVOCA.search(t):
            try:
                n = len(UA.findall(resolucion(x)))
            except Exception:
                n = None
            if n != 0:
                r.append({**x, "ua": n})
    return r


def publicados():
    return {a["id"] for f in (R / "avisos").glob("*.json") for a in lee(f, {"avisos": []})["avisos"]}


def recoger(hoy=None):
    hoy = hoy or date.today()
    e = lee(R / "estado.json", {})
    hasta, vistos, ya = dict(e.get("hasta", {})), set(e.get("vistos", [])), publicados()
    C, fallos = [], []
    for n, f in LEE.items():
        try:
            L, fin = f(hasta.get(n) or (hoy - timedelta(8)).isoformat(), hoy)
            C += [x for x in {x["id"]: x for x in L}.values() if x["id"] not in vistos | ya]
            hasta[n] = fin
        except Exception as x:  # una fuente caída no impide leer las demás; se reintenta al día siguiente desde la misma fecha
            fallos.append(n)
            print(f"NO SE HA PODIDO LEER {n}: {type(x).__name__}: {str(x)[:200]}")
    C = criba_ayudas(C)
    escribe(T / "candidatos.json", {"hasta": hasta, "fallos": fallos, "candidatos": C})
    for x in C:
        print(f"{x['id']} | {x['fecha']} | {x['seccion'][:28]} | {x['de'][:60]} | {x['titulo'][:420]}" + ("" if "ua" not in x else f" | AYUDA: la Universidad de Alicante figura {x['ua']} veces" if x["ua"] else " | AYUDA: no se ha podido comprobar si figura la Universidad de Alicante"))
    print(f"\n{len(C)} candidatos. Leído hasta: {hasta}. Sin leer: {fallos or 'ninguna'}")
    print("Si eliges una convalidación o corrección del BOE cuyo contenido está en otra norma, lee esa norma (python3 actualidad.py texto BOE-A-...) y añade al aviso el campo «original» con su id: el enlace llevará a ella.")


def ver_texto(i):
    C = {x["id"]: x for x in lee(T / "candidatos.json", {"candidatos": []})["candidatos"]}
    x = C.get(i) or (ID_BOE.fullmatch(i) and {"fuente": "BOE", "titulo": i, "enlace": VER_BOE + i})
    if not x:
        sys.exit("Ese id no está entre los candidatos.")
    if x["fuente"] == "BOE":
        h = baja(f"https://www.boe.es/diario_boe/xml.php?id={i}").decode("utf-8", "replace")
        m = re.search(r"<fecha_vigencia>(\d{4})(\d\d)(\d\d)", h)
        t = ("Entrada en vigor según el BOE: " + "-".join(m.groups()) + "\n" if m else "") + texto(h[h.find("<texto>"):])
    else:
        b = baja(x["enlace"] if x["fuente"] != "BOUA" else "https://www.boua.ua.es/Acuerdos/DescargarAcuerdo/" + i[5:])
        if b[:4] == b"%PDF":
            t = de_pdf(b)
        else:
            t = texto(b.decode("utf-8", "replace"))
    if x.get("ua"):  # las listas son larguísimas y llevan nombres: solo lo que rodea a la universidad
        L = resolucion(x).splitlines()
        v = sorted({k for i, l in enumerate(L) if UA.search(l) for k in range(max(0, i - 3), i + 4)})
        t = t[:6000] + "\n\nDONDE FIGURA LA UNIVERSIDAD DE ALICANTE (puede llevar nombres de personas: no los publiques):\n" + "\n".join(L[k] for k in v[:250])
    print(x["titulo"], x["enlace"], re.sub(r"[ \t]+", " ", t), sep="\n\n")


def fallos_de(a, cand):
    """Por qué no vale un aviso; vacío si está bien."""
    m, c = [], cand.get(a.get("id"))
    if not c:
        return ["el id no está entre los candidatos"]
    if set(a) - {"id", "titulo", "resumen", "referencia", "temas", "vigor", "original"}:
        m.append("sobran campos")
    for k, n, x in (("titulo", 15, 110), ("resumen", 40, 480), ("referencia", 5, 140)):
        if not isinstance(a.get(k), str) or not n <= len(a[k]) <= x or re.search(r"[<>\n]|https?:", a[k]):
            m.append(f"{k}: entre {n} y {x} letras, sin enlaces, etiquetas ni saltos de línea")
    if not isinstance(a.get("temas"), list) or not a["temas"] or not set(a["temas"]) <= set(TEMAS):
        m.append(f"temas: uno o más de {TEMAS}")
    if a.get("original") is not None:  # la norma convalidada o corregida, para que el enlace lleve a donde está lo que se cuenta
        try:
            bien = ID_BOE.fullmatch(a["original"]) and b"<texto>" in baja("https://www.boe.es/diario_boe/xml.php?id=" + a["original"])
        except (OSError, TypeError):
            bien = False
        if not bien or c["fuente"] != "BOE":
            m.append("original: el id del BOE de la norma convalidada o corregida, por ejemplo BOE-A-2026-26373")
    if a.get("vigor") is not None:
        try:
            date.fromisoformat(a["vigor"])
        except (TypeError, ValueError):
            m.append("vigor: AAAA-MM-DD")
        if c["fuente"] not in NORMAS:
            m.append("vigor: una noticia no entra en vigor")
    if re.search(r"\b\d{8}[A-Z]\b|\*{3}\d{3,4}|[\w.]+@[\w.]+", json.dumps(a, ensure_ascii=False)):
        m.append("parece llevar un dato personal")
    return m


def guardar():
    c = lee(T / "candidatos.json", None)
    if c is None:
        sys.exit("Primero: python actualidad.py recoger")
    cand, L = {x["id"]: x for x in c["candidatos"]}, lee(T / "avisos.json", [])
    mal = [(a.get("id"), m) for a in L for m in [fallos_de(a, cand)] if m]
    if len({a.get("id") for a in L}) != len(L):
        mal.append(("", ["hay avisos repetidos"]))
    if mal:
        sys.exit("No se ha guardado nada:\n" + "\n".join(f"- {i}: {'; '.join(m)}" for i, m in mal))
    ya = publicados()
    for a in L:
        x = cand[a["id"]]
        if a["id"] in ya:
            continue
        f = R / "avisos" / f"{x['fecha'][:7]}.json"
        d = lee(f, {"avisos": []})
        d["avisos"].append({"id": a["id"], "fecha": x["fecha"], "tipo": "norma" if x["fuente"] in NORMAS else "noticia", "fuente": x["fuente"], "titulo": a["titulo"],
                            "resumen": a["resumen"], "referencia": a["referencia"], "temas": [t for t in TEMAS if t in a["temas"]], "vigor": a.get("vigor"), "enlace": VER_BOE + a["original"] if a.get("original") else x["enlace"]})
        d["avisos"].sort(key=lambda v: (v["fecha"], v["id"]), reverse=True)
        escribe(f, d)
    e = lee(R / "estado.json", {})
    nov = [x["id"] for x in c["candidatos"] if x["fuente"] not in NORMAS]
    escribe(R / "estado.json", {"revisado": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "hasta": c["hasta"], "fallos": c["fallos"],
                                "meses": sorted((f.stem for f in (R / "avisos").glob("*.json")), reverse=True), "vistos": (e.get("vistos", []) + nov)[-300:]})
    print(f"Guardados {len(L)} avisos.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    o = sys.argv[1:] or [""]
    if o[0] == "recoger":
        recoger()
    elif o[0] == "texto" and len(o) == 2:
        ver_texto(o[1])
    elif o[0] == "guardar":
        guardar()
    else:
        sys.exit(__doc__)
