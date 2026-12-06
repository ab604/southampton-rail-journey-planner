"""05 Percentiles, CSV outputs and the self-contained map.

Usage: 05_outputs.py [--profile sou2h|gb]

Per station, travel times across the 120 departure minutes are summarised as
p25 / p50 / p75 (inverted-CDF percentiles, i.e. actual observed values).
Minutes with no journey within the profile's horizon count as +infinity, so a
station reachable from only some departure minutes gets a correspondingly
worse percentile (or none).

Outputs (in the profile's out_dir):
  main CSV       median <= cutoff
  context CSV    cutoff < median <= horizon (sou2h only)
  not_reached    rail-served stations with no median within the horizon (gb)
  map HTML       MapLibre GL + Esri "Light Gray Canvas Base" vector basemap.
                 Library, style and data are embedded; tiles load online.
"""

import base64
import hashlib
import json
import posixpath
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as cfg  # noqa: E402

VENDOR = cfg.INTERIM / "vendor"

# MapLibre GL JS 4.7.1; hashes match jsDelivr's published file hashes.
MAPLIBRE = {
    "maplibre-gl.js": ("https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js",
                       "sha256-vpYzxNhw4m+zfxz+XFp3GBZnEUAD6hYgeseFDY2ordE="),
    "maplibre-gl.css": ("https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css",
                        "sha256-V2sIX92Uh6ZaGSFTKMHghsB85b9toJtmazgG09AI2uk="),
}

# Esri Light Gray Canvas Base (vector), public item on ArcGIS Online.
ESRI_TILES = ("https://basemaps.arcgis.com/arcgis/rest/services/"
              "World_Basemap_v2/VectorTileServer")
ESRI_STYLE = ("https://www.arcgis.com/sharing/rest/content/items/"
              "291da5eab3a0412593b66d384379f89f/resources/styles/root.json")
ESRI_ATTRIBUTION = ("Powered by Esri | Esri, TomTom, Garmin, FAO, NOAA, USGS, "
                    "© OpenStreetMap contributors, and the GIS User Community")

# matplotlib viridis at 0, 0.1, ..., 1
VIRIDIS = ["#440154", "#482475", "#414487", "#355f8d", "#2a788e", "#21918c",
           "#22a884", "#44bf70", "#7ad151", "#bddf26", "#fde725"]
CONTEXT_COLOUR = "#9e9e9e"


def viridis(n: int) -> list[str]:
    """n colours along viridis, reversed: short journeys bright, long dark."""
    rgb = np.array([[int(h[i:i + 2], 16) for i in (1, 3, 5)] for h in VIRIDIS], float)
    x = np.linspace(0, 1, len(VIRIDIS))
    out = []
    for t in np.linspace(1, 0, n):
        c = [np.interp(t, x, rgb[:, k]) for k in range(3)]
        out.append("#" + "".join(f"{round(v):02x}" for v in c))
    return out


def vendor(name: str) -> str:
    url, sri = MAPLIBRE[name]
    path = VENDOR / name
    if not path.exists():
        VENDOR.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(url, path)
    data = path.read_bytes()
    digest = "sha256-" + base64.b64encode(hashlib.sha256(data).digest()).decode()
    if digest != sri:
        raise ValueError(f"{name}: integrity mismatch ({digest} != {sri})")
    return data.decode("utf-8")


def absolute_url(url: str) -> str:
    """Resolve against the style URL and collapse any '..' segments."""
    parts = urllib.parse.urlsplit(urllib.parse.urljoin(ESRI_STYLE, url))
    path = posixpath.normpath(parts.path)
    return urllib.parse.urlunsplit(parts._replace(path=path)).replace("%7B", "{").replace("%7D", "}")


def esri_style() -> dict:
    """Esri's style JSON, adapted for MapLibre (explicit tile URL template,
    absolute sprite URL, attribution)."""
    path = VENDOR / "esri_light_gray_root.json"
    if not path.exists():
        VENDOR.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(ESRI_STYLE, path)
    style = json.loads(path.read_text(encoding="utf-8"))
    (src_name,) = style["sources"]
    style["sources"][src_name] = {
        "type": "vector",
        "tiles": [ESRI_TILES + "/tile/{z}/{y}/{x}.pbf"],
        "maxzoom": 15,
        "attribution": ESRI_ATTRIBUTION,
    }
    style["sprite"] = absolute_url(style["sprite"])
    style["glyphs"] = absolute_url(style["glyphs"])
    return style


def summarise(name: str, prof: dict) -> tuple[pl.DataFrame, pl.DataFrame]:
    work = cfg.work_dir(name)
    stations = pl.read_parquet(work / "network" / "stations.parquet")
    tt = pl.read_parquet(work / "travel_times.parquet")
    origin = stations.filter(pl.col("crs") == cfg.ORIGIN_CRS)["idx"][0]
    candidates = stations.filter(
        pl.col("rail_served")
        & (pl.col("idx") != origin)
        & ~pl.col("crs").is_in(list(prof["exclude_crs"]))
    ).select("idx", "name", "crs", "lat", "lon")

    # Journey duration (first departure -> arrival), over the distinct
    # journeys a traveller ready between 09:00 and 10:59 would take.
    rides = (
        tt.unique(["idx", "first_dep_s"])
        .group_by("idx")
        .agg(ride_p50=pl.col("ride_min").median(), ride_min=pl.col("ride_min").min(),
             journeys=pl.len())
    )
    per = (
        tt.group_by("idx")
        .agg(
            "tt_min",
            reachable_minutes=pl.len(),
            changes=pl.col("changes").mode().min(),
            final_leg=pl.col("last_mode").mode().min(),
        )
    )
    n = cfg.TIME_WINDOW_MIN
    mats = [np.concatenate([np.asarray(v, float), np.full(n - len(v), np.inf)])
            for v in per["tt_min"].to_list()]
    q = np.percentile(np.vstack(mats), cfg.PERCENTILES, axis=1, method="inverted_cdf")
    q = np.where(np.isfinite(q), q, np.nan)

    out = (
        per.drop("tt_min")
        .with_columns(
            pl.Series(f"p{p}", q[k]).fill_nan(None) for k, p in enumerate(cfg.PERCENTILES)
        )
        .join(candidates, on="idx")
        .join(rides, on="idx", how="left")
        .filter(pl.col("p50").is_not_null())
        .with_columns(iqr=pl.col("p75") - pl.col("p25"))
        .sort("p50", "name")
        .unique("crs", keep="first", maintain_order=True)
    )
    journeys = pl.read_parquet(work / "journeys_0900.parquet").select(
        "idx", example_0900="legs", example_arrive="arrive"
    )
    out = out.join(journeys, on="idx", how="left").select(
        station="name", crs="crs", lat="lat", lon="lon",
        p25="p25", p50="p50", p75="p75", iqr="iqr",
        ride_p50="ride_p50", ride_min="ride_min", journeys="journeys",
        changes="changes", final_leg="final_leg",
        reachable_minutes="reachable_minutes",
        example_0900="example_0900", example_arrive="example_arrive",
    )
    not_reached = candidates.join(out.select("crs"), on="crs", how="anti").select(
        station="name", crs="crs", lat="lat", lon="lon"
    )
    return out, not_reached


def bands_for(prof: dict) -> list[dict]:
    w, k, unit = prof["band_width_min"], prof["max_bands"], prof["band_unit"]
    div = 60 if unit == "h" else 1
    cols = viridis(k)
    last_open = prof["cutoff_min"] > w * k  # final band is open-ended
    out = []
    for i in range(k):
        lo, hi = i * w // div, (i + 1) * w // div
        label = f"{lo}+ {unit}" if (last_open and i == k - 1) else f"{lo}–{hi} {unit}"
        out.append({"label": label, "col": cols[i]})
    return out


def fmt_dur(m: float | None) -> str | None:
    if m is None:
        return None
    m = int(m)
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min"


def write_map(prof: dict, main: pl.DataFrame, context: pl.DataFrame,
              origin: dict, meta: dict) -> None:
    bands = bands_for(prof)
    w = prof["band_width_min"]

    def features(df: pl.DataFrame, in_bands: bool) -> dict:
        feats = []
        # Longest first, so shorter journeys are drawn on top.
        for r in df.sort("p50", descending=True).iter_rows(named=True):
            band = min(int(r["p50"] // w), len(bands) - 1)
            rband = min(int(r["ride_p50"] // w), len(bands) - 1)
            feats.append({
                "type": "Feature",
                "geometry": {"type": "Point",
                             "coordinates": [round(r["lon"], 5), round(r["lat"], 5)]},
                "properties": {
                    "n": r["station"], "c": r["crs"],
                    "p50": fmt_dur(r["p50"]), "p25": fmt_dur(r["p25"]),
                    "p75": fmt_dur(r["p75"]), "ch": r["changes"], "fl": r["final_leg"],
                    "ride": fmt_dur(r["ride_p50"]), "ride_min": fmt_dur(r["ride_min"]),
                    "nj": r["journeys"], "ex": r["example_0900"],
                    "col": bands[band]["col"] if in_bands else CONTEXT_COLOUR,
                    "col_ride": bands[rband]["col"] if in_bands else CONTEXT_COLOUR,
                    "b": band, "rb": rband,
                },
            })
        return {"type": "FeatureCollection", "features": feats}

    payload = {
        "main": features(main, True),
        "context": features(context, False) if context.height else None,
        "origin": origin, "bands": bands, "contextCol": CONTEXT_COLOUR, "meta": meta,
        "style": esri_style(),
    }
    html = (TEMPLATE
            .replace("/*MAPLIBRE_CSS*/", vendor("maplibre-gl.css"))
            .replace("/*MAPLIBRE_JS*/", vendor("maplibre-gl.js"))
            .replace("/*DATA*/", json.dumps(payload, ensure_ascii=False)))
    (prof["out_dir"] / prof["map_html"]).write_text(html, encoding="utf-8")


def main() -> None:
    name, prof = cfg.profile()
    prof["out_dir"].mkdir(parents=True, exist_ok=True)
    df, not_reached = summarise(name, prof)
    main_set = df.filter(pl.col("p50") <= prof["cutoff_min"])
    context = df.filter(pl.col("p50") > prof["cutoff_min"])
    main_set.write_csv(prof["out_dir"] / prof["main_csv"])
    if prof["context_csv"]:
        context.write_csv(prof["out_dir"] / prof["context_csv"])
    if name != "sou2h":
        not_reached.write_csv(prof["out_dir"] / "not_reached.csv")

    work = cfg.work_dir(name)
    stations = pl.read_parquet(work / "network" / "stations.parquet")
    o = stations.filter(pl.col("crs") == cfg.ORIGIN_CRS).row(0, named=True)
    net_meta = json.loads((work / "network" / "meta.json").read_text())
    meta = {
        "title": f"Rail from {o['name']} {prof['title']}",
        "date": net_meta["date"],
        "window": f"departing 09:00–{9 + cfg.TIME_WINDOW_MIN // 60 - 1:02d}:59",
        "source": f"RDG timetable via {cfg.GTFS_REPO} {cfg.GTFS_TAG}",
        "context_label": (f"Median {prof['cutoff_min']}–{prof['max_trip_min']} min"
                          if prof["context_csv"] else None),
    }
    write_map(prof, main_set, context if prof["context_csv"] else context.clear(),
              {"n": o["name"], "la": o["lat"], "lo": o["lon"]}, meta)

    print(f"[{name}] stations in main set: {main_set.height}")
    if prof["context_csv"]:
        print(f"[{name}] context set: {context.height}")
    print(f"[{name}] rail-served stations not reached within horizon: {not_reached.height}")
    print(main_set.group_by(band=(pl.col("p50") // prof["band_width_min"]).cast(pl.Int32))
          .len().sort("band").transpose(include_header=True))


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Rail journey times from Southampton Central</title>
<style>/*MAPLIBRE_CSS*/</style>
<style>
  html, body, #map { height: 100%; margin: 0; }
  body { font: 13px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif; color: #1f1f1f; }
  .panel { position: absolute; z-index: 2; background: #fff; padding: 8px 12px;
           border-radius: 6px; box-shadow: 0 1px 4px rgba(0,0,0,.25); max-width: 300px;
           max-height: calc(100% - 90px); overflow: auto; }
  .panel > summary { cursor: pointer; font-weight: 600; font-size: 14px; list-style: none;
                     display: flex; align-items: center; gap: 6px; }
  .panel > summary::-webkit-details-marker { display: none; }
  .panel > summary::after { content: "▾"; font-size: 11px; color: #666; margin-left: auto; }
  .panel:not([open]) > summary::after { content: "▸"; }
  .panel[open] > summary { margin-bottom: 6px; }
  .panel > summary:focus-visible { outline: 2px solid #2a5db0; outline-offset: 2px; }
  @media (max-width: 640px) {
    .panel { max-width: calc(100% - 40px); font-size: 12px; }
    #info { max-width: 60%; }
    #legend { bottom: 48px; }
    .maplibregl-ctrl-bottom-left .maplibregl-ctrl-group { display: none; }  /* pinch to zoom */
  }
  #info { top: 10px; left: 10px; }
  #legend { bottom: 30px; right: 10px; }
  #toggles { top: 10px; right: 10px; }
  .panel h2 { font-size: 13px; margin: 0 0 4px; }
  .panel p { margin: 2px 0; color: #555; }
  .row { display: flex; align-items: center; gap: 8px; margin: 2px 0; }
  .sw { width: 12px; height: 12px; border-radius: 50%; border: 1px solid #333; flex: none; }
  .pop h3 { margin: 0 0 4px; font-size: 14px; }
  .pop table { border-collapse: collapse; }
  .pop td { padding: 1px 8px 1px 0; vertical-align: top; }
  .pop .ex { margin-top: 6px; color: #555; font-size: 12px; max-width: 320px; }
  .bulk { font-weight: normal; font-size: 12px; margin-left: 6px; }
  .bulk a { color: #2a5db0; }
  #legend label.row { cursor: pointer; }
  .origin { background: #d6266e; width: 14px; height: 14px; border-radius: 50%;
            border: 3px solid #fff; box-shadow: 0 0 0 1px #333; }
  .origin-label { position: absolute; left: 20px; top: -2px; white-space: nowrap;
                  background: #fff; padding: 1px 5px; border-radius: 3px;
                  font-size: 12px; box-shadow: 0 1px 3px rgba(0,0,0,.3); }
</style>
</head>
<body>
<div id="map"></div>
<details class="panel" id="info" open><summary id="info-title">About this map</summary><div class="body"></div></details>
<details class="panel" id="toggles" open><summary>Layers</summary><div class="body"></div></details>
<details class="panel" id="legend" open><summary>Legend</summary><div class="body"></div></details>
<script>/*MAPLIBRE_JS*/</script>
<script>
const D = /*DATA*/;
const esc = s => String(s ?? '').replace(/[&<>"']/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

// Panels start collapsed on small screens (or a narrow iframe).
if (window.matchMedia('(max-width: 640px)').matches)
  document.querySelectorAll('details.panel').forEach(d => d.removeAttribute('open'));

document.getElementById('info-title').textContent = D.meta.title;
document.querySelector('#info .body').innerHTML =
  '<p>Median times for a traveller ready to leave between 09:00 and 10:59 on ' +
  esc(D.meta.date) + '. Choose door to door (including the wait for the next train) or ' +
  'train journey time in the legend. Click a station for details.</p>' +
  '<p style="font-size:11px">' + esc(D.meta.source) + '</p>';

// metric -> [colour property, band property, value property, label]
const METRICS = {
  door: ['col', 'b', 'p50', 'Door to door (incl. wait)'],
  ride: ['col_ride', 'rb', 'ride', 'Train journey time'],
};
document.querySelector('#legend .body').innerHTML =
  '<h2>Colour by</h2>' + Object.entries(METRICS).map(([k, m], i) =>
    '<label class="row"><input type="radio" name="metric" value="' + k + '"' + (i ? '' : ' checked') +
    '> ' + m[3] + '</label>').join('') +
  '<h2 style="margin-top:6px">Median <span class="bulk">' +
  '<a href="#" data-all="1">all</a> · <a href="#" data-all="0">none</a></span></h2>' +
  D.bands.map((b, i) => '<label class="row"><input type="checkbox" data-band="' + i + '" checked>' +
    '<span class="sw" style="background:' + b.col + '"></span>' + esc(b.label) + '</label>').join('') +
  (D.context ? '<label class="row"><input type="checkbox" data-layer="context">' +
    '<span class="sw" style="background:' + D.contextCol + '"></span>' +
    esc(D.meta.context_label) + '</label>' : '');

const map = new maplibregl.Map({
  container: 'map', style: D.style, center: [D.origin.lo, D.origin.la], zoom: 7,
  attributionControl: { compact: false }
});
map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-left');

const currentMetric = () => document.querySelector('input[name=metric]:checked').value;
const activeBands = () => [...document.querySelectorAll('#legend input[data-band]')]
  .filter(cb => cb.checked).map(cb => Number(cb.dataset.band));
// Show only stations whose band (for the current measure) is ticked.
function applyBands() {
  if (!map.getLayer('main')) return;
  const [colProp, bandProp] = METRICS[currentMetric()];
  map.setPaintProperty('main', 'circle-color', ['get', colProp]);
  map.setFilter('main', ['in', ['get', bandProp], ['literal', activeBands()]]);
}
document.querySelectorAll('input[name=metric], #legend input[data-band]')
  .forEach(el => el.addEventListener('change', applyBands));
document.querySelectorAll('#legend a[data-all]').forEach(a => a.addEventListener('click', ev => {
  ev.preventDefault();
  document.querySelectorAll('#legend input[data-band]').forEach(cb => { cb.checked = a.dataset.all === '1'; });
  applyBands();
}));
const legNote = fl => fl && fl !== 'RAIL'
  ? ' (last leg: ' + esc(fl.toLowerCase().replace('|', '/')) + ')' : '';
function popupHtml(p) {
  return '<div class="pop"><h3>' + esc(p.n) + ' (' + esc(p.c) + ')</h3><table>' +
    '<tr><td>Door to door*</td><td><b>' + esc(p.p50) + '</b> median</td></tr>' +
    '<tr><td></td><td>IQR ' + esc(p.p25 ?? '–') + ' to ' + esc(p.p75 ?? 'beyond horizon') + '</td></tr>' +
    '<tr><td>Train journey</td><td><b>' + esc(p.ride) + '</b> median, fastest ' + esc(p.ride_min) +
      ' (' + esc(p.nj) + ' journeys)</td></tr>' +
    '<tr><td>Typical changes</td><td>' + esc(p.ch) + legNote(p.fl) + '</td></tr></table>' +
    (p.ex ? '<div class="ex">Ready at 09:00: ' + esc(p.ex) + '</div>' : '') +
    '<div class="ex">*Ready to leave at a random minute 09:00–10:59, including the wait for the next train.</div></div>';
}

const layers = [['main', D.main, 5.5, true, 'Stations']];
if (D.context) layers.push(['context', D.context, 4, false, D.meta.context_label]);

map.on('load', () => {
  for (const [id, data, r, visible] of layers) {
    map.addSource(id, { type: 'geojson', data });
    map.addLayer({ id, type: 'circle', source: id,
      layout: { visibility: visible ? 'visible' : 'none' },
      paint: { 'circle-color': ['get', id === 'main' ? METRICS[currentMetric()][0] : 'col'],
               'circle-radius': ['interpolate', ['linear'], ['zoom'], 5, r - 2, 9, r + 1, 12, r + 3],
               'circle-stroke-color': '#222', 'circle-stroke-width': 0.8,
               'circle-opacity': 0.92 } });
    const hover = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 8 });
    map.on('mousemove', id, e => {
      map.getCanvas().style.cursor = 'pointer';
      const p = e.features[0].properties;
      const v = id === 'main' ? p[METRICS[currentMetric()][2]] : p.p50;
      hover.setLngLat(e.lngLat).setHTML(esc(p.n) + ': <b>' + esc(v) + '</b>').addTo(map);
    });
    map.on('mouseleave', id, () => { map.getCanvas().style.cursor = ''; hover.remove(); });
    map.on('click', id, e => {
      hover.remove();
      new maplibregl.Popup({ maxWidth: '360px' }).setLngLat(e.lngLat)
        .setHTML(popupHtml(e.features[0].properties)).addTo(map);
    });
  }
  const el = document.createElement('div');
  el.className = 'origin';
  el.innerHTML = '<span class="origin-label">' + esc(D.origin.n) + ' (origin)</span>';
  new maplibregl.Marker({ element: el }).setLngLat([D.origin.lo, D.origin.la]).addTo(map);

  const b = new maplibregl.LngLatBounds();
  D.main.features.forEach(f => b.extend(f.geometry.coordinates));
  map.fitBounds(b, { padding: 40, duration: 0 });
});

document.querySelector('#toggles .body').innerHTML = layers.map(([id, data, , vis, label]) =>
  '<label class="row"><input type="checkbox" data-layer="' + id + '"' + (vis ? ' checked' : '') +
  '> ' + esc(label) + ' (' + data.features.length + ')</label>').join('');
// Layer checkboxes (top-right panel and legend) stay in sync.
document.querySelectorAll('input[data-layer]').forEach(cb => cb.addEventListener('change', () => {
  document.querySelectorAll('input[data-layer="' + cb.dataset.layer + '"]')
    .forEach(other => { other.checked = cb.checked; });
  map.setLayoutProperty(cb.dataset.layer, 'visibility', cb.checked ? 'visible' : 'none');
}));
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
