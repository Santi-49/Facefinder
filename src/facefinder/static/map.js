// Photos on a map, gathered in piles that open as one gets closer
let map = null;

function startMap(points, media = '/media', tries = 0) {
  const box = document.getElementById('map');
  if ((!box || !window.L) && tries < 100) {
    setTimeout(() => startMap(points, media, tries + 1), 50);
    return;
  }
  map = L.map(box, { worldCopyJump: true, zoomControl: false });
  L.control.zoom({ zoomInTitle: 'Acercar', zoomOutTitle: 'Alejar' }).addTo(map);
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  }).addTo(map);
  const piles = L.layerGroup().addTo(map);

  const draw = () => {
    piles.clearLayers();
    const area = map.getBounds().pad(0.2);
    const cells = new Map();
    points.forEach(([lat, lon, id]) => {
      if (!area.contains([lat, lon])) return;
      const { x, y } = map.project([lat, lon]);
      const key = `${Math.floor(x / 84)}:${Math.floor(y / 84)}`;
      const cell = cells.get(key) ?? { ids: [], lat: 0, lon: 0 };
      cell.ids.push(id);
      cell.lat += lat;
      cell.lon += lon;
      cells.set(key, cell);
    });
    cells.forEach(({ ids, lat, lon }) => {
      const icon = L.divIcon({
        className: 'pin',
        iconSize: [60, 60],
        html: `<img src="${media}/thumb/${ids[0]}" alt="">`
          + (ids.length > 1 ? `<b>${ids.length.toLocaleString('es')}</b>` : ''),
      });
      const centre = [lat / ids.length, lon / ids.length];
      L.marker(centre, { icon, title: ids.length > 1 ? `${ids.length} fotos` : '1 foto' })
        .on('click', () => map.flyTo(centre, Math.min(map.getZoom() + 3, 18), { duration: 0.5 }))
        .addTo(piles);
    });
    const seen = map.getBounds();
    const { lat, lng } = map.getCenter();
    box.dispatchEvent(new CustomEvent('moved', {
      detail: {
        ids: points.filter((point) => seen.contains([point[0], point[1]])).map((point) => point[2]),
        centre: [lat, lng],
        zoom: map.getZoom(),
      },
    }));
  };
  map.on('moveend', draw);
  map.fitBounds(points.map(([lat, lon]) => [lat, lon]), { padding: [50, 50], maxZoom: 12 });
}

function goTo(lat, lon) {
  map?.flyTo([lat, lon], 11, { duration: 0.8 });
}
