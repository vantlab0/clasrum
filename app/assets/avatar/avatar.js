(() => {
  const headRig = document.getElementById('headRig');
  const frontPupilL = document.getElementById('front-pupil-left');
  const frontPupilR = document.getElementById('front-pupil-right');
  const frontLidTopL = document.getElementById('front-lid-top-left');
  const frontLidLineL = document.getElementById('front-lid-line-left');
  const frontLidTopR = document.getElementById('front-lid-top-right');
  const frontLidLineR = document.getElementById('front-lid-line-right');
  const frontJaw = document.getElementById('front-jaw');
  const frontUpperBeak = document.getElementById('front-upper-beak');

  const state = {
    eyeX: 0, eyeY: 0, targetEyeX: 0, targetEyeY: 0,
    blinkProgress: 0, blinkPhase: 0, isBlinking: false,
    nextBlinkTime: performance.now() + 2000,
    nextSaccadeTime: performance.now() + 1400,
    mouthOpen: 0.24,
    mouthWidth: 1,
    pointerActive: false,
    externalLevel: 0,
    lastExternalAt: 0,
    speaking: false,
  };

  function clamp(v, min, max) { return Math.max(min, Math.min(max, v)); }

  // Flutter -> JS bridge. level: 0..1 (or 0..100).
  window.setTutorAudioLevel = function(level) {
    const n = Number(level);
    if (!Number.isFinite(n)) return;
    const normalized = n > 1 ? clamp(n / 100, 0, 1) : clamp(n, 0, 1);
    state.externalLevel = normalized;
    state.lastExternalAt = performance.now();
  };

  window.setTutorSpeaking = function(speaking) {
    state.speaking = !!speaking;
    if (!speaking) {
      state.externalLevel = 0;
      state.lastExternalAt = performance.now();
    }
  };

  function triggerBlink() {
    state.isBlinking = true;
    state.blinkPhase = 0;
  }

  let lastTime = performance.now();
  function animate(now) {
    const dt = Math.min((now - lastTime) / 1000, 0.1);
    lastTime = now;
    const t = now / 1000;

    if (!state.isBlinking && now >= state.nextBlinkTime) {
      triggerBlink();
      const doubleBlink = Math.random() < 0.18;
      state.nextBlinkTime = now + (doubleBlink ? 320 : 2200 + Math.random() * 3200);
    }

    if (state.isBlinking) {
      state.blinkPhase += dt * 13.5;
      if (state.blinkPhase >= Math.PI) {
        state.blinkProgress = 0;
        state.isBlinking = false;
      } else {
        state.blinkProgress = Math.sin(state.blinkPhase);
      }
    }

    if (!state.pointerActive && now >= state.nextSaccadeTime) {
      state.targetEyeX = (Math.random() - 0.5) * 0.7;
      state.targetEyeY = (Math.random() - 0.5) * 0.55;
      state.nextSaccadeTime = now + 1100 + Math.random() * 2200;
    }

    state.eyeX += (state.targetEyeX - state.eyeX) * 0.16;
    state.eyeY += (state.targetEyeY - state.eyeY) * 0.16;
    const px = state.eyeX * 9.0;
    const py = state.eyeY * 8.0;
    frontPupilL.style.transform = `translate(${px}px, ${py}px)`;
    frontPupilR.style.transform = `translate(${px}px, ${py}px)`;

    const frontTopY = 148 + state.blinkProgress * 84;
    frontLidTopL.setAttribute('y', frontTopY - 90);
    frontLidLineL.setAttribute('y1', frontTopY);
    frontLidLineL.setAttribute('y2', frontTopY);
    frontLidTopR.setAttribute('y', frontTopY - 90);
    frontLidLineR.setAttribute('y1', frontTopY);
    frontLidLineR.setAttribute('y2', frontTopY);

    // Mouth driven by tutor audio level from Flutter (no mic access here).
    // While speaking, hold the last fed playback level even if no new slice
    // has been pushed for a few hundred ms (native buffer still playing);
    // only close when playback actually stops (speaking=false) or a fresh
    // zero level arrives.
    const ageMs = now - state.lastExternalAt;
    const live = ageMs < 250;
    const level = state.speaking
      ? (live ? state.externalLevel : state.externalLevel * 0.995)
      : (live ? state.externalLevel : 0);
    let targetMouthOpen = 0.24 + Math.sin(t * 2.2) * 0.015;
    let targetMouthWidth = 1.0;
    if (level > 0.01) {
      const voiceAmplitude = Math.pow(clamp(level, 0, 1), 0.85);
      targetMouthOpen = 0.24 + voiceAmplitude * 1.4;
      targetMouthWidth = 0.96 + voiceAmplitude * 0.16;
    } else {
      // decay stale level
      state.externalLevel *= 0.85;
    }

    const lerpSpeed = targetMouthOpen > state.mouthOpen ? 0.45 : 0.28;
    state.mouthOpen += (targetMouthOpen - state.mouthOpen) * lerpSpeed;
    state.mouthWidth += (targetMouthWidth - state.mouthWidth) * 0.28;

    const open = clamp((state.mouthOpen - 0.24) / 0.76, 0, 1); // 0..1
    const jawScaleY = 1 + open * 0.7;
    const jawDrop = open * 6;
    frontJaw.style.transform = `translate(0px, ${jawDrop}px) scale(${state.mouthWidth}, ${jawScaleY})`;
    const upperLift = Math.max(0, state.mouthOpen - 0.32) * -4.5;
    frontUpperBeak.style.transform = `translateY(${upperLift}px)`;

    const speechEnergy = Math.max(0, state.mouthOpen - 0.28);
    // Anchored: only subtle natural sway/tilt, never positional jumps.
    const headY = Math.sin(t * 2.0) * 1.2 - speechEnergy * 1.5;
    const headRot = Math.sin(t * 1.2) * 0.7 + Math.sin(t * 5.5) * (speechEnergy * 1.2);
    headRig.style.transform = `translateY(${headY}px) rotate(${headRot}deg)`;

    requestAnimationFrame(animate);
  }

  window.addEventListener('pointermove', (e) => {
    state.pointerActive = true;
    const normX = (e.clientX / window.innerWidth - 0.5) * 2;
    const normY = (e.clientY / window.innerHeight - 0.5) * 2;
    state.targetEyeX = clamp(normX, -1, 1);
    state.targetEyeY = clamp(normY, -1, 1);
  });
  window.addEventListener('pointerleave', () => { state.pointerActive = false; });

  window.addEventListener('message', (event) => {
    const data = event.data || {};
    if (data.type === 'tutor_audio') {
      if (typeof data.level === 'number') window.setTutorAudioLevel(data.level);
      if (typeof data.speaking === 'boolean') window.setTutorSpeaking(data.speaking);
    }
  });

  requestAnimationFrame(animate);
})();
