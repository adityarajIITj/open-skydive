import { useEffect, useRef } from "react";
import * as THREE from "three";

/** Real Three.js GLSL WebGL Warp Field background (ThreeUI Warp Field inspired, Better Stack palette). */
export function WarpFieldCanvas({ speed = 6.0 }: { speed?: number }) {
  const hostRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(
      70,
      host.clientWidth / Math.max(1, host.clientHeight),
      0.1,
      400,
    );
    camera.position.z = 8;

    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" });
    } catch {
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(host.clientWidth, host.clientHeight);
    host.appendChild(renderer.domElement);

    const count = 650;
    const positions = new Float32Array(count * 3);
    const scales = new Float32Array(count);
    const tints = new Float32Array(count * 3);
    const palette = [
      new THREE.Color("#98a4f7"), // Better Stack soft indigo
      new THREE.Color("#5e8bff"), // electric blue
      new THREE.Color("#2dd480"), // emerald pulse
    ];

    for (let i = 0; i < count; i++) {
      const angle = Math.random() * Math.PI * 2;
      const radius = 3.5 + Math.random() * 28;
      positions[i * 3] = Math.cos(angle) * radius;
      positions[i * 3 + 1] = Math.sin(angle) * radius * 0.72;
      positions[i * 3 + 2] = -Math.random() * 180;
      scales[i] = 0.6 + Math.random() * 2.1;
      const c = palette[i % palette.length];
      tints[i * 3] = c.r;
      tints[i * 3 + 1] = c.g;
      tints[i * 3 + 2] = c.b;
    }

    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geo.setAttribute("aScale", new THREE.BufferAttribute(scales, 1));
    geo.setAttribute("aColor", new THREE.BufferAttribute(tints, 3));

    const mat = new THREE.ShaderMaterial({
      uniforms: {
        uTime: { value: 0 },
        uSpeed: { value: speed },
      },
      vertexShader: `
        uniform float uTime;
        uniform float uSpeed;
        attribute float aScale;
        attribute vec3 aColor;
        varying vec3 vColor;
        varying float vDepth;
        void main() {
          vColor = aColor;
          vec3 p = position;
          p.z = mod(p.z + uTime * uSpeed, 180.0) - 180.0;
          vec4 mv = modelViewMatrix * vec4(p, 1.0);
          gl_Position = projectionMatrix * mv;
          float d = max(1.0, -mv.z);
          gl_PointSize = clamp((aScale * 220.0) / d, 1.2, 14.0);
          vDepth = d;
        }
      `,
      fragmentShader: `
        varying vec3 vColor;
        varying float vDepth;
        void main() {
          vec2 c = gl_PointCoord - vec2(0.5);
          float dist = length(c);
          if (dist > 0.5) discard;
          float glow = pow(1.0 - dist * 2.0, 2.2);
          float fadeNear = smoothstep(2.0, 18.0, vDepth);
          float fadeFar = smoothstep(180.0, 45.0, vDepth);
          gl_FragColor = vec4(vColor, glow * fadeNear * fadeFar * 0.58);
        }
      `,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });

    const points = new THREE.Points(geo, mat);
    scene.add(points);

    let mx = 0;
    let my = 0;
    const onMouse = (e: MouseEvent) => {
      mx = (e.clientX / window.innerWidth - 0.5) * 2;
      my = (e.clientY / window.innerHeight - 0.5) * 2;
    };
    window.addEventListener("mousemove", onMouse);

    const onResize = () => {
      if (!host) return;
      camera.aspect = host.clientWidth / Math.max(1, host.clientHeight);
      camera.updateProjectionMatrix();
      renderer.setSize(host.clientWidth, host.clientHeight);
    };
    window.addEventListener("resize", onResize);

    let raf = 0;
    const clock = new THREE.Clock();
    const tick = () => {
      raf = requestAnimationFrame(tick);
      mat.uniforms.uTime.value = clock.getElapsedTime();
      camera.position.x += (mx * 1.4 - camera.position.x) * 0.035;
      camera.position.y += (-my * 0.9 - camera.position.y) * 0.035;
      camera.lookAt(0, 0, -40);
      renderer.render(scene, camera);
    };
    tick();

    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("mousemove", onMouse);
      window.removeEventListener("resize", onResize);
      geo.dispose();
      mat.dispose();
      renderer.dispose();
      if (renderer.domElement.parentNode === host) {
        host.removeChild(renderer.domElement);
      }
    };
  }, [speed]);

  return <div ref={hostRef} className="fixed inset-0 pointer-events-none z-0 opacity-85" />;
}
