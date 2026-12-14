// Private, example-based matching for a fixed camera looking at one pot at a time.
// Thresholds below are prototype choices. Check results on held-out photos of the real pots.
const potVision = (() => {
  const crops = ['Tomato', 'Lettuce', 'Pepper', 'Wheat'];
  const side = 128, count = side * side, required = 3;
  const empty = () => Object.fromEntries(crops.map(c => [c, []]));

  function features(pixels) {
    // Work on a square crop. Ignore dim and near-grey pixels before measuring foliage colour.
    const mask = new Uint8Array(count), hueBins = Array(8).fill(0), cells = Array(16).fill(0);
    let green = 0, yellow = 0, saturation = 0, texture = 0, edges = 0;
    for (let i = 0; i < count; i++) {
      const p = i * 4, r = pixels[p], g = pixels[p + 1], b = pixels[p + 2];
      const max = Math.max(r, g, b), span = max - Math.min(r, g, b);
      if (pixels[p + 3] < 128 || max < 36 || span < .20 * max || b === max) continue;
      const hue = max === g ? 120 + 60 * (b - r) / span : 60 * (g - b) / span;
      if (hue < 42 || hue >= 162) continue;
      if (hue < 72) yellow++; else green++;
      mask[i] = 1;
      hueBins[Math.floor((hue - 42) / 15)]++;
      saturation += span / max;
      const x = i % side, y = Math.floor(i / side);
      cells[Math.floor(y / 32) * 4 + Math.floor(x / 32)]++;
      // Thin blades and serrated leaves create more transitions per coloured pixel.
      if (x > 0 && mask[i - 1]) texture += Math.abs(g - pixels[p - 3]);
      if (y > 0 && mask[i - side]) texture += Math.abs(g - pixels[p - 4 * side + 1]);
    }
    const plant = green + yellow;
    if (plant < .08 * count || plant > .95 * count) return null;
    for (let i = 0; i < count; i++) {
      if (i % side && mask[i] !== mask[i - 1]) edges++;
      if (i >= side && mask[i] !== mask[i - side]) edges++;
    }
    // Distribution of colours, coarse silhouette, perimeter density and surface texture.
    const vector = [...hueBins.map(n => n / plant), ...cells.map(n => n / 1024),
      Math.min(1, 2 * edges / plant), Math.min(1, texture / plant / 45), saturation / plant];
    return {green: green / count, yellow: yellow / count, vector};
  }

  const distance = (a, b) => Math.sqrt(a.reduce((s, v, i) => s + (v - b[i]) ** 2, 0) / a.length);

  function predict(sample, examples) {
    if (!sample) return {crop: '', why: 'Frame one plant on a plain background with some space around its leaves.'};
    if (crops.some(c => examples[c].length < required))
      return {crop: '', why: 'Add at least three different examples of each crop to enable matching.'};
    // Average two nearest examples per class. No softmax or uncalibrated probability.
    const ranked = crops.map(crop => {
      const [first, second] = examples[crop].map(x => distance(x, sample.vector)).sort((a, b) => a - b);
      return {crop, score: (first + second) / 2};
    }).sort((a, b) => a.score - b.score);
    const [best, other] = ranked;
    if (best.score > .16) return {crop: '', why: 'The photo differs too much from the examples.'};
    if (other.score - best.score < .025 || best.score > .75 * other.score)
      return {crop: '', why: 'Two crops look too similar. Check the plant manually.'};
    return {crop: best.crop, why: 'Closest match to your labelled examples.'};
  }

  function describe(sample, reference) {
    const pct = n => (n * 100).toFixed(1) + '%';
    const description = `${pct(sample.green)} green · ${pct(sample.yellow)} yellow pixels`;
    if (!reference) return description;
    const yellowShare = x => x.yellow / (x.yellow + x.green);
    const delta = 100 * (yellowShare(sample) - yellowShare(reference));
    const trend = Math.abs(delta) < .05 ? 'unchanged' : `${delta > 0 ? '+' : ''}${delta.toFixed(1)} points`;
    return `${description}. Yellow share of coloured pixels ${trend} vs reference.`;
  }
  return {crops, side, empty, features, predict, describe};
})();

function setupPotVision(element, onObservation) {
  const {crops, side, empty, features, predict, describe} = potVision;
  const key = 'agora.vision.v1';
  const read = () => {
    try {
      const data = JSON.parse(localStorage.getItem(key));
      if (data && crops.every(c => Array.isArray(data.examples[c]) && data.examples[c].every(v =>
        Array.isArray(v) && v.length === 27 && v.every(Number.isFinite))) && Array.isArray(data.references)) return data;
    } catch { /* Persistent storage is optional. */ }
    return {examples: empty(), references: []};
  };
  const saved = read();
  let stream = null, sample = null, generation = 0;
  const by = name => element.querySelector('[data-photo="' + name + '"]');
  element.innerHTML = `
    <h2>Check a plant</h2>
    <p class="soft">Frame a single plant from above on a neutral background. Keep lighting and distance consistent.
      Confirm the crop in the pot controls before watering. A photo never starts a pump.</p>
    <div class="ctl-row">
      <label>Check <select data-photo="pot">${[1, 2, 3, 4].map(n => `<option>Pot ${n}</option>`).join('')}</select></label>
      <button type="button" class="btn" data-photo="camera">Start camera</button>
      <button type="button" class="btn primary" data-photo="capture" hidden>Capture</button>
      <button type="button" class="btn" data-photo="close" hidden>Stop camera</button>
      <button type="button" class="btn" data-photo="open">Choose photo</button>
      <input type="file" data-photo="file" accept="image/*" hidden>
    </div>
    <div class="ctl-row">
      <video data-photo="video" autoplay playsinline muted hidden style="width:min(230px,100%);aspect-ratio:1;object-fit:cover;border-radius:8px"></video>
      <canvas data-photo="image" width="${side}" height="${side}" hidden aria-label="Plant in the centre of the photo" style="border-radius:8px"></canvas>
      <div style="flex:1 1 205px" role="status">
        <strong data-photo="result">Waiting for a photo</strong>
        <p data-photo="details" class="soft"></p>
      </div>
      <button type="button" class="btn" data-photo="reference" hidden>Set pot reference</button>
    </div>
    <p class="note">Colour percentages cover the centre square of the photo. Set a new reference if you change plants.
      Yellowing can have several causes. Check the leaves and lighting. Photos stay in memory only.</p>
    <details class="disclosure" data-photo="training">
      <summary>Teach the camera <span class="soft small" data-photo="counts"></span></summary>
      <p class="soft">Teach all four crops with at least three distinct views each. Choose a known crop, then add
        the current capture or several labelled photos. Use a fresh photo to test it. This matches your own examples only.</p>
      <div class="ctl-row" style="margin:10px 0">
        <label>Known crop <select data-photo="label">${crops.map(c => `<option>${c}</option>`).join('')}</select></label>
        <button type="button" class="btn" data-photo="learn" disabled>Add current photo</button>
        <button type="button" class="btn" data-photo="batch">Add example files</button>
        <input type="file" data-photo="examples" accept="image/*" multiple hidden>
        <button type="button" class="btn" data-photo="clear">Clear camera data</button>
      </div>
      <p data-photo="notice" class="soft" role="status">Only numeric features and pot reference colours are saved in this browser.</p>
    </details>`;

  const index = () => by('pot').selectedIndex;
  const counts = () => { by('counts').textContent = crops.map(c => c + ' ' + saved.examples[c].length).join(' · '); };
  function save() {
    counts();
    try { localStorage.setItem(key, JSON.stringify(saved)); }
    catch { by('notice').textContent = 'Storage unavailable. Changes last until you reload.'; }
  }
  counts();
  function stop() {
    generation++;
    stream?.getTracks().forEach(track => track.stop());
    stream = by('video').srcObject = null;
    by('camera').hidden = false;
    by('video').hidden = by('capture').hidden = by('close').hidden = true;
  }
  function reset(message = 'Waiting for a photo') {
    stop();
    sample = null;
    by('reference').hidden = by('image').hidden = by('learn').disabled = true;
    by('image').getContext('2d').clearRect(0, 0, side, side);
    by('result').textContent = message;
    by('details').textContent = '';
  }
  function draw(source, canvas) {
    const w = source.videoWidth || source.width, h = source.videoHeight || source.height;
    const d = Math.min(w, h);
    if (!d) throw Error('No camera frame');
    const ctx = canvas.getContext('2d', {willReadFrequently: true});
    ctx.clearRect(0, 0, side, side);
    ctx.drawImage(source, (w - d) / 2, (h - d) / 2, d, d, 0, 0, side, side);
    return features(ctx.getImageData(0, 0, side, side).data);
  }
  function inspect(source) {
    sample = draw(source, by('image'));
    stop();
    by('image').hidden = false;
    by('learn').disabled = by('reference').hidden = !sample;
    const {crop, why} = predict(sample, saved.examples);
    const note = sample ? describe(sample, saved.references[index()]) : why;
    by('result').textContent = crop ? 'Possible match · ' + crop : 'Unknown crop';
    by('details').textContent = sample ? why + ' ' + note : why;
    onObservation({index: index(), crop, note});
  }
  by('pot').onchange = () => reset();
  by('close').onclick = () => reset();
  by('camera').onclick = async () => {
    reset('Waiting for camera permission…');
    const attempt = generation;
    by('camera').hidden = true;
    by('close').hidden = false;
    try {
      const media = await navigator.mediaDevices.getUserMedia({video: true, audio: false});
      if (attempt !== generation) return media.getTracks().forEach(t => t.stop());
      stream = by('video').srcObject = media;
      by('video').hidden = by('capture').hidden = false;
      by('result').textContent = 'Centre the leaves, then capture.';
      media.getVideoTracks()[0].onended = () => reset('Camera disconnected.');
    } catch { if (attempt === generation) reset('Camera unavailable. Choose a photo instead.'); }
  };
  by('capture').onclick = () => {
    if (by('video').readyState >= 2) inspect(by('video'));
  };
  by('open').onclick = () => by('file').click();
  by('file').onchange = async event => {
    const file = event.target.files[0];
    event.target.value = '';
    if (!file) return;
    reset('Reading photo…');
    const attempt = generation;
    try {
      const image = await createImageBitmap(file);
      try { if (attempt === generation) inspect(image); }
      finally { image.close(); }
    } catch { if (attempt === generation) reset('Could not read the photo. Try a JPEG or PNG.'); }
  };
  by('reference').onclick = () => {
    saved.references[index()] = {green: sample.green, yellow: sample.yellow};
    save();
    by('details').textContent = describe(sample) + '. Saved as the colour reference for this pot.';
  };

  async function train(files) {
    const label = by('label').value;
    let added = 0, skipped = 0;
    function add(s) {
      if (!s || Object.values(saved.examples).some(list => list.some(v => v.every((n, i) => n === s.vector[i])))) {
        skipped++;
        return;
      }
      saved.examples[label].push(s.vector);
      added++;
    }
    const controls = ['batch', 'clear', 'label', 'learn'];
    controls.forEach(name => { by(name).disabled = true; });
    const scratch = document.createElement('canvas');
    scratch.width = scratch.height = side;
    if (!files) add(sample);
    else for (const file of files) {
      try {
        const image = await createImageBitmap(file);
        try { add(draw(image, scratch)); }
        finally { image.close(); }
      } catch { skipped++; }
    }
    controls.forEach(name => { by(name).disabled = false; });
    by('learn').disabled = !sample;
    by('notice').textContent = `${label} · ${added} added. ${skipped} duplicate, unreadable or poorly framed. Test with a new photo.`;
    save();
  }
  by('learn').onclick = () => train();
  by('batch').onclick = () => by('examples').click();
  by('examples').onchange = event => {
    const files = [...event.target.files];
    event.target.value = '';
    if (files.length) train(files);
  };
  by('clear').onclick = () => {
    if (!confirm('Remove all training examples and colour references from this browser?')) return;
    saved.examples = empty();
    saved.references = [];
    reset();
    by('notice').textContent = 'Training data and pot references cleared.';
    save();
  };
  window.addEventListener('pagehide', stop);
  document.addEventListener('visibilitychange', () => { if (document.hidden && !by('close').hidden) reset(); });
  element.closest('details')?.addEventListener('toggle', event => {
    if (!event.target.open && !by('close').hidden) reset();
  });
  return stop;
}

if (typeof module !== 'undefined') module.exports = potVision;
