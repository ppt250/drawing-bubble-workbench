const workbenchContainer = document.querySelector("#idle-part-3d");
const workbenchArt = workbenchContainer?.closest(".idle-hero-art");
const marketingCanvas = document.querySelector("#marketing-part-3d");

if (workbenchContainer && workbenchArt) {
  initWorkbenchPart({ container: workbenchContainer, art: workbenchArt }).catch((error) => {
    console.warn("3D blueprint unavailable; keeping the SVG fallback.", error);
  });
}

if (marketingCanvas) {
  initWorkbenchPart({ container: marketingCanvas, art: marketingCanvas, canvas: marketingCanvas }).catch((error) => {
    console.warn("3D homepage drawing unavailable.", error);
  });
}

async function initWorkbenchPart({ container, art, canvas = null }) {
  const THREE = await import("https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const width = () => Math.max(container.clientWidth, 1);
  const height = () => Math.max(container.clientHeight, 1);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(36, width() / height(), 0.1, 500);
  camera.position.set(0, 36, 108);
  camera.lookAt(0, -2, 0);

  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, ...(canvas ? { canvas } : {}) });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(width(), height(), false);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  if (!canvas) container.appendChild(renderer.domElement);

  const palettes = {
    dark: { sky: 0x38bdf8, cyan: 0x22d3ee, indigo: 0x6366f1 },
    light: { sky: 0x2563eb, cyan: 0x0891b2, indigo: 0x4f46e5 },
  };
  const materialRegistry = [];
  const group = new THREE.Group();
  group.rotation.x = 0.22;
  scene.add(group);

  function register(material, role) {
    material.userData.role = role;
    materialRegistry.push(material);
    return material;
  }

  function edges(geometry, role, opacity) {
    const edgeGeometry = new THREE.EdgesGeometry(geometry, 14);
    const material = register(new THREE.LineBasicMaterial({
      color: palettes.dark[role],
      transparent: true,
      opacity,
    }), role);
    return new THREE.LineSegments(edgeGeometry, material);
  }

  function ghost(geometry, opacity) {
    const material = register(new THREE.MeshBasicMaterial({
      color: palettes.dark.indigo,
      transparent: true,
      opacity,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    }), "ghost");
    return new THREE.Mesh(geometry, material);
  }

  function ring(radius, y, role, opacity, segments = 72) {
    const points = [];
    for (let index = 0; index <= segments; index += 1) {
      const angle = (index / segments) * Math.PI * 2;
      points.push(new THREE.Vector3(Math.cos(angle) * radius, y, Math.sin(angle) * radius));
    }
    const material = register(new THREE.LineBasicMaterial({
      color: palettes.dark[role],
      transparent: true,
      opacity,
    }), role);
    return new THREE.Line(new THREE.BufferGeometry().setFromPoints(points), material);
  }

  function dashed(start, end, role, opacity) {
    const material = register(new THREE.LineDashedMaterial({
      color: palettes.dark[role],
      dashSize: 2.6,
      gapSize: 1.8,
      transparent: true,
      opacity,
    }), role);
    const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints([start, end]), material);
    line.computeLineDistances();
    return line;
  }

  const plateGeometry = new THREE.CylinderGeometry(34, 34, 8, 64);
  group.add(edges(plateGeometry, "sky", 0.92));
  group.add(ghost(plateGeometry, 0.045));

  const boreGeometry = new THREE.CylinderGeometry(13, 13, 11, 48, 1, true);
  group.add(edges(boreGeometry, "cyan", 0.96));
  group.add(ring(13, 5.5, "cyan", 0.9));
  group.add(ring(13, -5.5, "cyan", 0.45));

  const holeGeometry = new THREE.CylinderGeometry(5, 5, 9.5, 24, 1, true);
  const holePositions = [];
  for (let index = 0; index < 4; index += 1) {
    const angle = index * Math.PI / 2 + Math.PI / 4;
    const x = Math.cos(angle) * 22;
    const z = Math.sin(angle) * 22;
    holePositions.push([x, z]);

    const hole = edges(holeGeometry, "sky", 0.86);
    hole.position.set(x, 0, z);
    group.add(hole);

    const upperRing = ring(5, 4.8, "sky", 0.76, 32);
    upperRing.position.set(x, 0, z);
    group.add(upperRing);

    const lowerRing = ring(5, -4.8, "sky", 0.35, 32);
    lowerRing.position.set(x, 0, z);
    group.add(lowerRing);
  }

  group.add(dashed(new THREE.Vector3(-48, 0, 0), new THREE.Vector3(48, 0, 0), "sky", 0.32));
  group.add(dashed(new THREE.Vector3(0, 0, -48), new THREE.Vector3(0, 0, 48), "sky", 0.32));
  group.add(dashed(new THREE.Vector3(0, -16, 0), new THREE.Vector3(0, 22, 0), "sky", 0.28));

  let grid = null;
  function buildGrid(mode) {
    if (grid) {
      scene.remove(grid);
      grid.geometry.dispose();
      grid.material.dispose();
    }
    const light = mode === "light";
    grid = new THREE.PolarGridHelper(
      54,
      12,
      6,
      72,
      light ? 0x8ba3c4 : palettes.dark.sky,
      light ? 0xa5b0f0 : palettes.dark.indigo,
    );
    grid.material.transparent = true;
    grid.material.opacity = light ? 0.22 : 0.12;
    grid.position.y = -18;
    scene.add(grid);
  }

  function bubbleTexture(number, mode) {
    const light = mode === "light";
    const canvas = document.createElement("canvas");
    canvas.width = 128;
    canvas.height = 128;
    const context = canvas.getContext("2d");
    const gradient = context.createLinearGradient(0, 0, 128, 128);
    gradient.addColorStop(0, light ? "#0891b2" : "#22d3ee");
    gradient.addColorStop(1, light ? "#4f46e5" : "#6366f1");
    context.beginPath();
    context.arc(64, 64, 50, 0, Math.PI * 2);
    context.fillStyle = light ? "rgba(255,255,255,.96)" : "rgba(7,14,26,.94)";
    context.fill();
    context.lineWidth = 7;
    context.strokeStyle = gradient;
    context.stroke();
    context.fillStyle = light ? "#0e7490" : "#8ff4ff";
    context.font = "700 60px Rajdhani, DIN Alternate, sans-serif";
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.fillText(number, 64, 67);
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.anisotropy = 4;
    return texture;
  }

  const bubbleDefinitions = [
    { number: "1", anchor: new THREE.Vector3(0, 6, 10), position: new THREE.Vector3(22, 26, 16) },
    { number: "2", anchor: new THREE.Vector3(holePositions[0][0], 5, holePositions[0][1]), position: new THREE.Vector3(40, 12, -2) },
    { number: "3", anchor: new THREE.Vector3(-32, 0, 6), position: new THREE.Vector3(-42, 12, 14) },
    { number: "4", anchor: new THREE.Vector3(-6, -5, 0), position: new THREE.Vector3(-18, -26, 20) },
  ];
  const bubbles = [];
  const leaders = [];

  bubbleDefinitions.forEach((definition) => {
    const bubble = new THREE.Sprite(new THREE.SpriteMaterial({
      map: bubbleTexture(definition.number, "dark"),
      transparent: true,
      depthWrite: false,
    }));
    bubble.userData.number = definition.number;
    bubble.position.copy(definition.position);
    bubble.scale.set(9.5, 9.5, 1);
    group.add(bubble);
    bubbles.push(bubble);

    const leader = dashed(definition.anchor, definition.position, "cyan", 0.55);
    group.add(leader);
    leaders.push(leader);
  });

  const scanRing = ring(1, -17.5, "cyan", 0.6, 96);
  scanRing.material.blending = THREE.AdditiveBlending;
  scene.add(scanRing);
  buildGrid("dark");

  let dragging = false;
  let previousX = 0;
  let previousY = 0;
  let tilt = 0.22;
  let tiltTarget = 0.22;

  container.addEventListener("pointerdown", (event) => {
    dragging = true;
    previousX = event.clientX;
    previousY = event.clientY;
    container.setPointerCapture?.(event.pointerId);
  });

  container.addEventListener("pointermove", (event) => {
    if (!dragging) return;
    const deltaX = event.clientX - previousX;
    const deltaY = event.clientY - previousY;
    previousX = event.clientX;
    previousY = event.clientY;
    group.rotation.y += deltaX * 0.01;
    tiltTarget = Math.max(-0.35, Math.min(0.85, tiltTarget + deltaY * 0.006));
  });

  function stopDragging(event) {
    dragging = false;
    if (event?.pointerId !== undefined && container.hasPointerCapture?.(event.pointerId)) {
      container.releasePointerCapture(event.pointerId);
    }
  }
  container.addEventListener("pointerup", stopDragging);
  container.addEventListener("pointercancel", stopDragging);

  let appliedMode = null;
  function setTheme(mode) {
    if (mode === appliedMode) return;
    appliedMode = mode;
    const palette = palettes[mode] || palettes.dark;
    materialRegistry.forEach((material) => {
      const role = material.userData.role;
      if (role === "ghost") {
        if (mode === "light") {
          material.color.setHex(0x93c5fd);
          material.blending = THREE.NormalBlending;
          material.opacity = 0.34;
        } else {
          material.color.setHex(palettes.dark.indigo);
          material.blending = THREE.AdditiveBlending;
          material.opacity = 0.045;
        }
        material.needsUpdate = true;
        return;
      }
      if (palette[role] !== undefined) material.color.setHex(palette[role]);
    });
    bubbles.forEach((bubble) => {
      const previousTexture = bubble.material.map;
      bubble.material.map = bubbleTexture(bubble.userData.number, mode);
      bubble.material.needsUpdate = true;
      previousTexture?.dispose();
    });
    buildGrid(mode);
  }

  const currentMode = () => document.body.classList.contains("theme-light") ? "light" : "dark";
  setTheme(currentMode());
  new MutationObserver(() => setTheme(currentMode())).observe(document.body, {
    attributes: true,
    attributeFilter: ["class"],
  });

  new ResizeObserver(() => {
    camera.aspect = width() / height();
    camera.updateProjectionMatrix();
    renderer.setSize(width(), height(), false);
  }).observe(container);

  const clock = new THREE.Clock();
  function animate() {
    requestAnimationFrame(animate);
    const elapsed = clock.getElapsedTime();
    const motionEnabled = !reducedMotion.matches;

    if (!dragging && motionEnabled) group.rotation.y += 0.0045;
    tilt += (tiltTarget - tilt) * 0.08;
    group.rotation.x = tilt;

    bubbles.forEach((bubble, index) => {
      bubble.position.y = bubbleDefinitions[index].position.y
        + (motionEnabled ? Math.sin(elapsed * 1.4 + index * 1.7) * 1.1 : 0);
      const positions = leaders[index].geometry.attributes.position;
      positions.setXYZ(1, bubble.position.x, bubble.position.y, bubble.position.z);
      positions.needsUpdate = true;
    });

    const progress = motionEnabled ? (elapsed * 0.32) % 1 : 0.42;
    const radius = 4 + progress * 48;
    scanRing.scale.set(radius, 1, radius);
    scanRing.material.opacity = 0.5 * (1 - progress);
    renderer.render(scene, camera);
  }

  art.classList.add("is-3d-ready");
  animate();
}
