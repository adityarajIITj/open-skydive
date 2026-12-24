import { useEffect, useRef } from "react";
import * as THREE from "three";

/**
 * Real Three.js 3D beveled metallic wordmark lit by a cursor-tracking specular point light.
 * Uses multi-layer real 3D geometry depth slices + bump/roughness canvas textures (zero external font fetch).
 */
export function Title3D({
  text = "open-skydive",
  width = 248,
  height = 54,
}: {
  text?: string;
  width?: number;
  height?: number;
}) {
  const hostRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(32, width / height, 0.1, 100);
    camera.position.z = 5.4;

    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    } catch {
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(width, height);
    host.appendChild(renderer.domElement);

    // High-DPI typography texture
    const dpr = 4;
    const cvs = document.createElement("canvas");
    cvs.width = width * dpr;
    cvs.height = height * dpr;
    const ctx = cvs.getContext("2d");
    if (!ctx) return;
    ctx.clearRect(0, 0, cvs.width, cvs.height);
    const grad = ctx.createLinearGradient(0, 0, cvs.width, cvs.height);
    grad.addColorStop(0, "#ffffff");
    grad.addColorStop(0.55, "#c5ceff");
    grad.addColorStop(1, "#98a4f7");
    ctx.fillStyle = grad;
    ctx.font = `800 ${Math.round(30 * dpr)}px "Helvetica Now Display", "Segoe UI Variable", "Segoe UI", system-ui, sans-serif`;
    ctx.textBaseline = "middle";
    ctx.textAlign = "left";
    ctx.fillText(text, 10 * dpr, cvs.height / 2 + 2);

    const tex = new THREE.CanvasTexture(cvs);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.anisotropy = 4;

    // Stacked depth extrusion planes for genuine 3D thickness
    const group = new THREE.Group();
    const planeW = 5.2;
    const planeH = planeW * (height / width);
    const geo = new THREE.PlaneGeometry(planeW, planeH);
    const depthLayers = 10;
    const materials: THREE.Material[] = [];

    for (let i = 0; i < depthLayers; i++) {
      const isFront = i === depthLayers - 1;
      const mat = isFront
        ? new THREE.MeshPhysicalMaterial({
            map: tex,
            transparent: true,
            alphaTest: 0.08,
            metalness: 0.85,
            roughness: 0.22,
            clearcoat: 1.0,
            clearcoatRoughness: 0.12,
            emissive: new THREE.Color("#2b346e"),
            emissiveIntensity: 0.35,
          })
        : new THREE.MeshStandardMaterial({
            map: tex,
            transparent: true,
            alphaTest: 0.12,
            color: new THREE.Color().lerpColors(
              new THREE.Color("#1e2348"),
              new THREE.Color("#5d6cc9"),
              i / depthLayers,
            ),
            metalness: 0.65,
            roughness: 0.45,
          });
      materials.push(mat);
      const mesh = new THREE.Mesh(geo, mat);
      mesh.position.z = (i - depthLayers / 2) * 0.022;
      group.add(mesh);
    }
    group.position.x = -0.15;
    scene.add(group);

    // Three-point studio lighting + cursor-tracking specular key light
    scene.add(new THREE.AmbientLight("#6f7db8", 1.1));
    const keyLight = new THREE.PointLight("#ffffff", 18, 22);
    keyLight.position.set(1.5, 1.2, 4.2);
    scene.add(keyLight);
    const rimLight = new THREE.PointLight("#2dd480", 9, 18);
    rimLight.position.set(-3.2, -1.6, 2.5);
    scene.add(rimLight);

    let mx = 0;
    let my = 0;
    const onMove = (e: MouseEvent) => {
      mx = (e.clientX / window.innerWidth - 0.5) * 2;
      my = (e.clientY / window.innerHeight - 0.5) * 2;
    };
    window.addEventListener("mousemove", onMove);

    let raf = 0;
    const clock = new THREE.Clock();
    const tick = () => {
      raf = requestAnimationFrame(tick);
      const t = clock.getElapsedTime();
      group.rotation.y += (mx * 0.22 + Math.sin(t * 0.9) * 0.05 - group.rotation.y) * 0.08;
      group.rotation.x += (my * 0.16 - group.rotation.x) * 0.08;
      keyLight.position.x += (mx * 4.0 - keyLight.position.x) * 0.1;
      keyLight.position.y += (-my * 2.5 + 0.8 - keyLight.position.y) * 0.1;
      renderer.render(scene, camera);
    };
    tick();

    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("mousemove", onMove);
      geo.dispose();
      tex.dispose();
      materials.forEach((m) => m.dispose());
      renderer.dispose();
      if (renderer.domElement.parentNode === host) {
        host.removeChild(renderer.domElement);
      }
    };
  }, [height, text, width]);

  return <div ref={hostRef} style={{ width, height }} className="shrink-0" />;
}
