// The image catalog (catalog.json, written by scripts/website/build_catalog.py):
// the menu of products, each a collection of the tile API (tiles.js) with the
// text around its map (title, colorbar, source, time controls).
//
// World coordinates used by the maps' pan / zoom logic, axes and scale bar:
// EPSG:3857 meters relative to the center of the extent (Greater New Haven,
// the home view; the maps pan anywhere), with y up. `origin` is that center
// in absolute EPSG:3857 meters. deck.gl itself draws in longitude / latitude
// (MapView); see mapview.js.

const R = 6378137; // Web Mercator sphere radius (m)

export async function loadCatalog(url = "catalog.json") {
  const res = await fetch(url, { cache: "no-cache" });
  if (!res.ok) throw new Error(`${url}: ${res.status} ${res.statusText}`);
  return new Catalog(await res.json());
}

// #region catalog-class
export class Catalog {
  constructor(data) {
    this.data = data;
    const b = data.extent.bounds;
    this.origin = [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2];
    this.extent = this.worldBounds(b);
    this.lngLatExtent = [...this.worldToLngLat(this.extent[0], this.extent[1]), ...this.worldToLngLat(this.extent[2], this.extent[3])];
    // Pan limits: the whole Web Mercator world (the extent above is only the home view).
    this.lngLatLimits = [-180, -85, 180, 85];
    this.limits = [...this.lonLatToWorld(-180, -85), ...this.lonLatToWorld(180, 85)];
    this.extentTitle = data.extent.title;
    this.tree = data.tree;
    this.items = new Map(); // id -> product (with .path: ancestor labels, .parent: group)
    this.order = []; // product ids, menu order
    const walk = (node, path, parent) => {
      if (node.collection) {
        node.path = path;
        node.parent = parent;
        this.items.set(node.id, node);
        this.order.push(node.id);
      } else {
        for (const c of node.children) walk(c, [...path, node.label], node);
      }
    };
    for (const n of this.tree) walk(n, [], null);
  }
// #endregion catalog-class

  get isEmpty() {
    return this.order.length === 0;
  }

  // #region world-coordinates
  /** EPSG:3857 [xmin, ymin, xmax, ymax] -> world [left, bottom, right, top]. */
  worldBounds(b) {
    const [ox, oy] = this.origin;
    return [b[0] - ox, b[1] - oy, b[2] - ox, b[3] - oy];
  }

  lonLatToWorld(lon, lat) {
    const x = (R * lon * Math.PI) / 180;
    const y = R * Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360));
    return [x - this.origin[0], y - this.origin[1]];
  }

  worldToLon(x) {
    return (((x + this.origin[0]) / R) * 180) / Math.PI;
  }

  worldToLat(y) {
    return ((2 * Math.atan(Math.exp((y + this.origin[1]) / R)) - Math.PI / 2) * 180) / Math.PI;
  }

  worldToLngLat(x, y) {
    return [this.worldToLon(x), this.worldToLat(y)];
  }

  latToWorldY(lat) {
    return this.lonLatToWorld(0, lat)[1];
  }
  // #endregion world-coordinates

  /** Ground meters per world (Web Mercator) meter at a world y. */
  groundScale(y) {
    return Math.cos((this.worldToLat(y) * Math.PI) / 180);
  }

  /** The product with this id, or null. */
  get(id) {
    return (id && this.items.get(id)) || null;
  }

  /** The id `step` places away from `id` among its siblings in the menu (wrapping). */
  sibling(id, step) {
    const item = this.items.get(id);
    const sibs = item.parent ? item.parent.children.filter((c) => c.collection) : this.order.map((i) => this.items.get(i));
    const i = sibs.indexOf(item);
    return sibs[(i + step + sibs.length) % sibs.length].id;
  }

  /** Colorbar of a product ({label, colors, vmin, vmax, scale, extend, under, over}), or null. */
  colorbar(p) {
    return p.key ?? null;
  }

  /** Attributions of a product's provider (e.g. a basemap's). */
  attributions(p) {
    return p.attribution ?? [];
  }
}
