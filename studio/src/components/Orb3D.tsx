import { useEffect, useRef } from "react";
import * as THREE from "three";
import type { AgentState } from "../types";

const STATE_HEX: Record<AgentState, string> = {
  idle: "#98a4f7",
  running: "#2dd480",
  yielded: "#f6b33d",
  aborted: "#ff5c66",
};

/** Real Three.js GLSL volumetric plasma orb with Fresnel rim glow and orbiting particle halo. */
export function Orb3D({ state, size = 128 }: { state: AgentState; size?: number }) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const stateRef = useRef<AgentState>(state);
  stateRef.current = state;

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 100);
    camera.position.z = 3.6;

    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" });
    } catch {
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(size, size);
    host.appendChild(renderer.domElement);

    const sphereGeo = new THREE.SphereGeometry(0.92, 64, 64);
    const sphereMat = new THREE.ShaderMaterial({
      uniforms: {
        uTime: { value: 0 },
        uEnergy: { value: 1.0 },
        uColorA: { value: new THREE.Color("#98a4f7") },
        uColorB: { value: new THREE.Color("#262f6b") },
      },
      vertexShader: `
        uniform float uTime;
        uniform float uEnergy;
        varying vec3 vNormal;
        varying vec3 vView;
        varying float vWave;
        void main() {
          float w = sin(position.x * 4.2 + uTime * 2.0 * uEnergy)
                  * cos(position.y * 4.2 + uTime * 1.6 * uEnergy)
                  * sin(position.z * 3.8 - uTime * 1.3 * uEnergy);
          vWave = w;
          vec3 displaced = position + normal * (w * 0.065 * uEnergy);
          vec4 mv = modelViewMatrix * vec4(displaced, 1.0);
          vNormal = normalize(normalMatrix * normal);
          vView = normalize(-mv.xyz);
          gl_Position = projectionMatrix * mv;
        }
      `,
      fragmentShader: `
        uniform vec3 uColorA;
        uniform vec3 uColorB;
        varying vec3 vNormal;
        varying vec3 vView;
        varying float vWave;
        void main() {
          float fresnel = pow(1.0 - max(dot(vNormal, vView), 0.0), 2.6);
          float band = smoothstep(-0.8, 0.9, vWave);
          vec3 core = mix(uColorB, uColorA, band * 0.55 + 0.18);
          vec3 rim = mix(core, vec3(1.0), 0.35) * fresnel * 1.6;
          vec3 finalCol = core * 0.72 + rim;
          float alpha = clamp(0.45 + fresnel * 0.7 + band * 0.12, 0.0, 1.0);
          gl_FragColor = vec4(finalCol, alpha);
        }
      `,
      transparent: true,
    });
    const sphere = new THREE.Mesh(sphereGeo, sphereMat);
    scene.add(sphere);

    // Orbiting 3D particle ring
    const ringCount = 220;
    const ringPos = new Float32Array(ringCount * 3);
    for (let i = 0; i < ringCount; i++) {
      const a = (i / ringCount) * Math.PI * 2;
      const r = 1.24 + (Math.random() - 0.5) * 0.14;
      ringPos[i * 3] = Math.cos(a) * r;
      ringPos[i * 3 + 1] = (Math.random() - 0.5) * 0.12;
      ringPos[i * 3 + 2] = Math.sin(a) * r;
    }
    const ringGeo = new THREE.BufferGeometry();
    ringGeo.setAttribute("position", new THREE.BufferAttribute(ringPos, 3));
    const ringMat = new THREE.PointsMaterial({
      color: new THREE.Color("#98a4f7"),
      size: 0.045,
      transparent: true,
      opacity: 0.85,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const ring = new THREE.Points(ringGeo, ringMat);
    ring.rotation.x = 0.42;
    scene.add(ring);

    const targetColor = new THREE.Color("#98a4f7");
    let raf = 0;
    const clock = new THREE.Clock();
    const tick = () => {
      raf = requestAnimationFrame(tick);
      const t = clock.getElapsedTime();
      const s = stateRef.current;
      targetColor.set(STATE_HEX[s]);
      sphereMat.uniforms.uColorA.value.lerp(targetColor, 0.08);
      ringMat.color.lerp(targetColor, 0.08);
      const energy = s === "running" ? 1.55 : s === "aborted" ? 2.1 : s === "yielded" ? 0.65 : 0.9;
      sphereMat.uniforms.uEnergy.value += (energy - sphereMat.uniforms.uEnergy.value) * 0.06;
      sphereMat.uniforms.uTime.value = t;
      sphere.rotation.y = t * 0.35;
      ring.rotation.y = -t * (s === "running" ? 0.85 : 0.38);
      ring.rotation.z = Math.sin(t * 0.7) * 0.2;
      renderer.render(scene, camera);
    };
    tick();

    return () => {
      cancelAnimationFrame(raf);
      sphereGeo.dispose();
      sphereMat.dispose();
      ringGeo.dispose();
      ringMat.dispose();
      renderer.dispose();
      if (renderer.domElement.parentNode === host) {
        host.removeChild(renderer.domElement);
      }
    };
  }, [size]);

  return (
    <div
      ref={hostRef}
      style={{ width: size, height: size }}
      className="relative shrink-0 drop-shadow-[0_0_26px_rgba(152,164,247,0.28)]"
    />
  );
}
