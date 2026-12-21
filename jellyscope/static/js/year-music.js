/* The music of the Year in review (templates/year.html, static/js/year.js), made in the browser with Web Audio: no
   file, nobody's licence. Five pieces of its own - the instruments, the scales and the moods of kinds of film music
   are borrowed, the tunes are nobody's:

     1  spy     a spy on a mission  - a twanging guitar, a bass riff, brass stabs, the minor chord with a major seventh
                                      (E minor, 128 a minute)
     2  neon    a neon night        - an eighties synthesizer: octave bass, a big snare, a gliding lead (F minor, 100)
     3  world   another world       - a tribal disco: four on the floor, a bass jumping octaves, tribal toms, a
                                      shaker, a pentatonic flute, glass bells, a choir of air (E minor, 120)
     4  city    the city at night   - a distorted bass, a sequence in the echo, hard drums with a metal clang,
                                      glitches, a screaming lead; quiet, building, dropping, breaking down (D minor, 124)
     5  legend  an epic saga        - an orchestral disco: brass and strings over four on the floor, harp sweeps,
                                      timpani, a battle, the theme again in the major as a triumph (D minor, 122)

   Every piece is made of parts that build and fall and comes round again after a minute or so. One sound for all of
   them: a limiter keeps them loud and whole, a room (reverb), an echo, the bed breathing with the kick.

   window.JellyscopeYearMusic.make(n) gives {start, pause, resume, stop} (null without Web Audio); .keys names the
   pieces (year.js remembers the last one played by its name, so a new order keeps it); .playing says which piece
   started last. year.js plays one at random; in dev only (jellyscope/devtools.py) the Music button and ?music=N
   choose - templates/year.html then holds the names in the same order. */
(function () {
    "use strict";

    var KEYS = ["spy", "neon", "world", "city", "legend"];

    function make(choice) {
        var Context = window.AudioContext || window.webkitAudioContext;
        if (!Context) {
            return null;
        }
        // "playback": a larger buffer for the audio thread. The pieces are planned 0.4 s ahead, so the delay costs
        // nothing, and the heaviest pieces (thousands of nodes a minute) no longer run out of time on a slower device -
        // one of the causes of the pops the owner heard (21. 12. 2026). A browser that does not know the option gets
        // the default.
        var ctx;
        try {
            ctx = new Context({latencyHint: "playback"});
        } catch (error) {
            ctx = new Context();
        }
        var BEAT;                               // a beat and a sixteenth in seconds: from the piece's tempo (below)
        var SIXTEENTH;
        var limiter = ctx.createDynamicsCompressor();
        limiter.threshold.value = -10;
        limiter.knee.value = 4;
        limiter.ratio.value = 14;
        limiter.attack.value = 0.003;
        limiter.release.value = 0.2;
        var master = ctx.createGain();
        master.gain.value = 0.0001;
        limiter.connect(master);
        master.connect(ctx.destination);
        var mix = ctx.createGain();
        var drive = ctx.createGain();           // each piece's own loudness, before the limiter (it catches the overs)
        mix.connect(drive);
        drive.connect(limiter);
        var breath = ctx.createGain();          // the bed (chord washes, bass, arpeggios, strings): the kick ducks it
        var stage = ctx.createGain();           // and each part sets how present it is
        breath.connect(stage);
        stage.connect(mix);
        var room = ctx.createConvolver();
        room.connect(mix);
        var echo = ctx.createDelay(1.5);
        var feedback = ctx.createGain();
        feedback.gain.value = 0.35;
        var darken = ctx.createBiquadFilter();
        darken.type = "lowpass";
        darken.frequency.value = 2800;
        echo.connect(darken);
        darken.connect(feedback);
        feedback.connect(echo);
        darken.connect(mix);
        var noise = ctx.createBuffer(1, ctx.sampleRate * 2, ctx.sampleRate);
        var samples = noise.getChannelData(0);
        for (var sample = 0; sample < samples.length; sample += 1) {
            samples[sample] = Math.random() * 2 - 1;
        }

        // --- the plumbing ---
        function impulse(seconds) {
            var length = Math.floor(ctx.sampleRate * seconds);
            var buffer = ctx.createBuffer(2, length, ctx.sampleRate);
            for (var channel = 0; channel < 2; channel += 1) {
                var data = buffer.getChannelData(channel);
                for (var i = 0; i < length; i += 1) {
                    data[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / length, 3);
                }
            }
            return buffer;
        }
        function hz(pitch) {
            return 440 * Math.pow(2, (pitch - 69) / 12);
        }
        function envelope(gain, at, peak, attack, hold, release) {
            gain.gain.setValueAtTime(0.0001, at);
            gain.gain.exponentialRampToValueAtTime(peak, at + attack);
            if (hold > 0) {
                gain.gain.setValueAtTime(peak, at + attack + hold);
            }
            gain.gain.exponentialRampToValueAtTime(0.0001, at + attack + hold + release);
            return attack + hold + release;
        }
        // The end of a sound's way: panned, into a bus, with sends to the room and the echo.
        function finish(last, bus, sends, pan) {
            if (pan && ctx.createStereoPanner) {
                var panner = ctx.createStereoPanner();
                panner.pan.value = Math.max(-1, Math.min(1, pan));
                last.connect(panner);
                last = panner;
            }
            last.connect(bus);
            [[room, sends.room], [echo, sends.echo]].forEach(function (send) {
                if (send[1]) {
                    var amount = ctx.createGain();
                    amount.gain.value = send[1];
                    last.connect(amount);
                    amount.connect(send[0]);
                }
            });
        }
        // A source through its chain to the end of its way, sounding from `at` for `length` seconds.
        function route(source, chain, at, length, bus, sends, pan) {
            var last = source;
            chain.forEach(function (node) {
                last.connect(node);
                last = node;
            });
            finish(last, bus, sends, pan);
            source.start(at);
            source.stop(at + length + 0.05);
        }
        function vibrato(param, at, length, rate, depth) {
            var lfo = ctx.createOscillator();
            var amount = ctx.createGain();
            lfo.frequency.value = rate;
            amount.gain.setValueAtTime(0, at);
            amount.gain.linearRampToValueAtTime(depth, at + Math.min(0.35, length / 2));
            lfo.connect(amount);
            amount.connect(param);
            lfo.start(at);
            lfo.stop(at + length + 0.1);
        }
        // One note: o.peak, o.attack, o.hold, o.release (seconds), o.cutoff (Hz) with o.openTo at the end of the
        // attack and o.closeTo at the end, o.from (a note to glide from), o.detune, o.wobble [rate, depth], o.pan,
        // o.bus, o.sends.
        function synth(type, pitch, at, o) {
            var oscillator = ctx.createOscillator();
            var filter = ctx.createBiquadFilter();
            var gain = ctx.createGain();
            var attack = o.attack || 0.005;
            oscillator.type = type;
            oscillator.frequency.setValueAtTime(hz(o.from || pitch), at);
            if (o.from) {
                oscillator.frequency.exponentialRampToValueAtTime(hz(pitch), at + 0.07);      // a glide
            }
            if (o.detune) {
                oscillator.detune.setValueAtTime(o.detune, at);
            }
            if (o.wobble) {
                vibrato(oscillator.detune, at, (o.hold || 0) + o.release, o.wobble[0], o.wobble[1]);
            }
            filter.type = "lowpass";
            filter.frequency.setValueAtTime(o.cutoff, at);
            if (o.openTo) {
                filter.frequency.exponentialRampToValueAtTime(o.openTo, at + attack);
            }
            if (o.closeTo) {
                filter.frequency.exponentialRampToValueAtTime(o.closeTo, at + attack + (o.hold || 0) + o.release);
            }
            filter.Q.value = 0.8;
            var length = envelope(gain, at, o.peak, attack, o.hold || 0, o.release);
            route(oscillator, [filter, gain], at, length, o.bus || mix, o.sends || {}, o.pan);
        }
        function burst(at, peak, length, type, frequency, q, sends, pan) {
            var source = ctx.createBufferSource();
            var filter = ctx.createBiquadFilter();
            var gain = ctx.createGain();
            source.buffer = noise;
            filter.type = type;
            filter.frequency.setValueAtTime(frequency, at);
            filter.Q.value = q;
            envelope(gain, at, peak, 0.002, 0, length);
            route(source, [filter, gain], at, length, mix, sends || {}, pan);
        }
        // A soft clip for the distorted sounds (the curve is made once).
        var clip = null;
        function distortion() {
            if (!clip) {
                clip = new Float32Array(1024);
                for (var i = 0; i < clip.length; i += 1) {
                    clip[i] = Math.tanh(3 * (i / (clip.length - 1) * 2 - 1));
                }
            }
            var shaper = ctx.createWaveShaper();
            shaper.curve = clip;
            return shaper;
        }

        // --- the instruments ---
        function wash(chord, at, cutoff, level) {
            chord.forEach(function (pitch) {
                [-11, 0, 11].forEach(function (detune) {
                    synth("sawtooth", pitch, at, {peak: 0.05 * level, attack: 0.3, hold: BEAT * 4 - 0.5, release: 0.7,
                                                  cutoff: cutoff, detune: detune, pan: detune / 22, bus: breath,
                                                  sends: {room: 0.35}});
                });
            });
        }
        function pluck(pitch, at, pan, level) {
            synth("sawtooth", pitch, at, {peak: 0.17 * level, release: BEAT * 0.6, cutoff: 4500, closeTo: 500,
                                          pan: pan, bus: breath, sends: {room: 0.2, echo: 0.2}});
        }
        function bass(pitch, at, length, level) {
            synth("sawtooth", pitch, at, {peak: 0.3 * level, hold: length * 0.6, release: length * 0.4, cutoff: 900,
                                          closeTo: 250, bus: breath});
            synth("sine", pitch, at, {peak: 0.42 * level, hold: length * 0.6, release: length * 0.4, cutoff: 3000,
                                      bus: breath});
        }
        function lead(pitch, at, length, level, from) {
            synth("square", pitch, at, {peak: 0.13 * level, attack: 0.01, hold: length * 0.7, release: 0.25, cutoff: 3200,
                                        closeTo: 1500, from: from, sends: {room: 0.25, echo: 0.3}});
            synth("sawtooth", pitch, at, {peak: 0.1 * level, attack: 0.01, hold: length * 0.7, release: 0.25, cutoff: 3200,
                                          closeTo: 1500, detune: 8, from: from, sends: {room: 0.25, echo: 0.3}});
        }
        function brass(pitch, at, length, level, pan) {
            [-6, 6].forEach(function (detune) {
                var oscillator = ctx.createOscillator();
                var filter = ctx.createBiquadFilter();
                var gain = ctx.createGain();
                oscillator.type = "sawtooth";
                oscillator.frequency.setValueAtTime(hz(pitch), at);
                oscillator.detune.setValueAtTime(detune, at);
                vibrato(oscillator.detune, at + 0.15, length, 5.2, 9);
                filter.type = "lowpass";
                filter.Q.value = 1.2;
                filter.frequency.setValueAtTime(450, at);
                filter.frequency.exponentialRampToValueAtTime(2900, at + 0.08);    // the blare of the attack
                filter.frequency.exponentialRampToValueAtTime(1700, at + 0.35);
                var total = envelope(gain, at, 0.12 * level, 0.04, Math.max(0, length - 0.12), 0.22);
                route(oscillator, [filter, gain], at, total, mix, {room: 0.4}, pan);
            });
        }
        // A string section holding a note: four players, each with a vibrato of their own, the bow biting in.
        function strings(pitch, at, length, level, pan) {
            [-10, -3, 4, 11].forEach(function (detune, player) {
                synth("sawtooth", pitch, at, {peak: 0.036 * level, attack: 0.25, hold: Math.max(0, length - 0.3), release: 0.6,
                                              cutoff: 900, openTo: 2300, detune: detune, wobble: [4.9 + player * 0.35, 7],
                                              pan: pan + detune / 30, bus: breath, sends: {room: 0.5}});
            });
        }
        // The strings in short notes: tunes, runs, ostinatos, stabs, a tremolo.
        function bow(pitch, at, length, level, pan) {
            [-7, 7].forEach(function (detune) {
                synth("sawtooth", pitch, at, {peak: 0.06 * level, attack: 0.012, hold: length * 0.6, release: 0.12,
                                              cutoff: 2700, closeTo: 1200, detune: detune, pan: pan + detune / 25,
                                              bus: breath, sends: {room: 0.45}});
            });
        }
        function timpani(pitch, at, level) {
            var oscillator = ctx.createOscillator();
            var gain = ctx.createGain();
            oscillator.type = "sine";
            oscillator.frequency.setValueAtTime(hz(pitch) * 1.06, at);
            oscillator.frequency.exponentialRampToValueAtTime(hz(pitch), at + 0.08);
            route(oscillator, [gain], at, envelope(gain, at, 0.8 * level, 0.004, 0.05, 1.1), mix, {room: 0.35});
            burst(at, 0.25 * level, 0.09, "lowpass", 380, 0.8, {room: 0.2});
        }
        function guitar(pitch, at, length, level) {
            synth("sawtooth", pitch, at, {peak: 0.2 * level, attack: 0.003, hold: length * 0.45, release: 0.4, cutoff: 2700,
                                          closeTo: 750, wobble: [6, 18], pan: -0.15, sends: {room: 0.45, echo: 0.25}});
            synth("square", pitch, at, {peak: 0.08 * level, attack: 0.003, hold: length * 0.45, release: 0.35, cutoff: 1800,
                                        closeTo: 600, detune: 7, pan: -0.15, sends: {room: 0.45}});
        }
        function organ(chord, at, length, level) {
            chord.forEach(function (pitch) {
                [[0, 0.05], [12, 0.03], [19, 0.018]].forEach(function (drawbar) {
                    synth("sine", pitch + drawbar[0], at, {peak: drawbar[1] * level, attack: 0.03, hold: Math.max(0, length - 0.1),
                                                           release: 0.12, cutoff: 5000, wobble: [6.5, 7], bus: breath,
                                                           sends: {room: 0.3}});
                });
            });
        }
        // A choir singing "oh": two voices a note, each through the three resonances of the vowel side by side.
        function choir(chord, at, length, level) {
            chord.forEach(function (pitch, number) {
                [-8, 8].forEach(function (detune) {
                    var oscillator = ctx.createOscillator();
                    var gain = ctx.createGain();
                    oscillator.type = "sawtooth";
                    oscillator.frequency.setValueAtTime(hz(pitch), at);
                    oscillator.detune.setValueAtTime(detune, at);
                    vibrato(oscillator.detune, at, length + 1, 4.6 + detune / 40, 12);
                    [[580, 5, 1], [980, 6, 0.6], [2500, 8, 0.18]].forEach(function (formant) {
                        var filter = ctx.createBiquadFilter();
                        var weight = ctx.createGain();
                        filter.type = "bandpass";
                        filter.frequency.value = formant[0];
                        filter.Q.value = formant[1];
                        weight.gain.value = formant[2];
                        oscillator.connect(filter);
                        filter.connect(weight);
                        weight.connect(gain);
                    });
                    var total = envelope(gain, at, 0.16 * level, 0.6, Math.max(0, length - 0.7), 1);
                    finish(gain, breath, {room: 0.65}, (number - 1) * 0.4 + detune / 40);
                    oscillator.start(at);
                    oscillator.stop(at + total + 0.05);
                });
            });
        }
        // A whistle or a flute: a near-pure tone with breath at its start, a late vibrato, a flick from above if `cut`.
        function whistle(pitch, at, length, level, cut) {
            var hold = Math.max(0, length * 0.85 - 0.03);
            if (cut) {
                synth("triangle", pitch + 2, at - 0.05, {peak: 0.08 * level, release: 0.045, cutoff: 6000});
            }
            synth("triangle", pitch, at, {peak: 0.16 * level, attack: 0.03, hold: hold, release: 0.12, cutoff: 3800,
                                          wobble: [5.6, 14], sends: {room: 0.45, echo: 0.15}});
            synth("sine", pitch + 12, at, {peak: 0.025 * level, attack: 0.03, hold: hold, release: 0.1, cutoff: 8000});
            burst(at, 0.05 * level, Math.min(0.25, length), "bandpass", hz(pitch) * 2, 2.5, {room: 0.3});
        }
        function harp(pitch, at, level, pan) {
            synth("triangle", pitch, at, {peak: 0.2 * level, attack: 0.003, release: 1.8, cutoff: 3500, closeTo: 700, pan: pan,
                                          bus: breath, sends: {room: 0.4, echo: 0.1}});
            synth("sine", pitch + 12, at, {peak: 0.05 * level, attack: 0.003, release: 0.6, cutoff: 6000, pan: pan, bus: breath});
        }
        // A hand sweeping up the harp within `length` seconds.
        function sweep(chord, at, length, level) {
            var ladder = [chord[0], chord[1], chord[2], chord[0] + 12, chord[1] + 12, chord[2] + 12, chord[0] + 24, chord[1] + 24];
            ladder.forEach(function (pitch, number) {
                harp(pitch + 12, at + number * length / ladder.length, level, number / ladder.length - 0.5);
            });
        }
        // Bells of glass: a pure tone with two partials out of tune with it (that is what makes a bell).
        function bells(pitch, at, level, pan) {
            [[0, 1, 2.4], [17.58, 0.35, 0.9], [29.2, 0.12, 0.35]].forEach(function (partial) {
                synth("sine", pitch + partial[0], at, {peak: 0.09 * level * partial[1], attack: 0.002, release: partial[2],
                                                       cutoff: 12000, pan: pan, sends: {room: 0.5, echo: 0.25}});
            });
        }
        // A bass through the distortion, the filter closing after each note.
        function grit(pitch, at, length, level, open) {
            var oscillator = ctx.createOscillator();
            var filter = ctx.createBiquadFilter();
            var gain = ctx.createGain();
            oscillator.type = "sawtooth";
            oscillator.frequency.setValueAtTime(hz(pitch), at);
            filter.type = "lowpass";
            filter.Q.value = 4;
            filter.frequency.setValueAtTime(open, at);
            filter.frequency.exponentialRampToValueAtTime(180, at + length);
            var total = envelope(gain, at, 0.2 * level, 0.003, length * 0.5, length * 0.5);
            route(oscillator, [distortion(), filter, gain], at, total, breath, {});
            synth("sine", pitch, at, {peak: 0.3 * level, hold: length * 0.5, release: length * 0.5, cutoff: 2000, bus: breath});
        }
        // A deep boom under a downbeat: a sine falling into its note and dying slowly.
        function boom(pitch, at, length, level) {
            var oscillator = ctx.createOscillator();
            var gain = ctx.createGain();
            oscillator.type = "sine";
            oscillator.frequency.setValueAtTime(hz(pitch + 12), at);
            oscillator.frequency.exponentialRampToValueAtTime(hz(pitch), at + 0.06);
            route(oscillator, [gain], at, envelope(gain, at, 0.45 * level, 0.004, length * 0.3, length * 0.7), mix, {});
        }
        // A lead through the distortion: two saws pulling apart, gliding from the note before.
        function scream(pitch, at, length, level, from) {
            [-12, 12].forEach(function (detune) {
                var oscillator = ctx.createOscillator();
                var filter = ctx.createBiquadFilter();
                var gain = ctx.createGain();
                oscillator.type = "sawtooth";
                oscillator.frequency.setValueAtTime(hz(from || pitch), at);
                if (from) {
                    oscillator.frequency.exponentialRampToValueAtTime(hz(pitch), at + 0.06);
                }
                oscillator.detune.setValueAtTime(detune, at);
                vibrato(oscillator.detune, at + 0.2, length, 6, 14);
                filter.type = "lowpass";
                filter.Q.value = 2;
                filter.frequency.setValueAtTime(3600, at);
                var total = envelope(gain, at, 0.06 * level, 0.008, length * 0.8, 0.2);
                route(oscillator, [distortion(), filter, gain], at, total, mix, {room: 0.25, echo: 0.3}, detune / 40);
            });
        }
        // The kick ducks the bed: down to 0.4 within DUCK_DOWN, back to 1 within DUCK_BACK of a beat. Straight down to
        // 0.4 it clicked - the bed (a bass note, a chord) dropped by 60 % within one sample, a pop whenever the kick
        // did not cover it (the owner, 21. 12. 2026). The way back ends before the next ducking kick, half a beat later
        // at the closest (a neon night, the city at night): a kick that came while the bed was still on its way back
        // cut the ramp already sounding when the timer scheduled it late - a pop again (the review of 1.10.2).
        var DUCK_DOWN = 0.008;
        var DUCK_BACK = 0.45;
        function kick(at, level, still) {
            var oscillator = ctx.createOscillator();
            var gain = ctx.createGain();
            oscillator.type = "sine";
            oscillator.frequency.setValueAtTime(165, at);
            oscillator.frequency.exponentialRampToValueAtTime(45, at + 0.16);
            route(oscillator, [gain], at, envelope(gain, at, level, 0.003, 0.02, 0.36), mix, {});
            burst(at, 0.25 * level, 0.012, "highpass", 3000, 0.7);
            if (!still) {
                breath.gain.cancelScheduledValues(at);
                breath.gain.setValueAtTime(1, at);
                breath.gain.linearRampToValueAtTime(0.4, at + DUCK_DOWN);
                breath.gain.linearRampToValueAtTime(1, at + BEAT * DUCK_BACK);
            }
        }
        function snare(at, peak, roomy) {
            burst(at, peak, 0.2, "bandpass", 1900, 0.8, {room: roomy || 0.25});
            synth("triangle", 55, at, {peak: peak * 0.6, release: 0.1, cutoff: 3000});
        }
        function clap(at, peak) {
            [0, 0.011, 0.023].forEach(function (delay) {
                burst(at + delay, peak, 0.09, "bandpass", 1250, 1.4, {room: 0.3}, 0.08);
            });
        }
        // Metal struck: partials out of tune with each other.
        function clang(at, peak) {
            [0, 6.6, 11.2].forEach(function (offset) {
                synth("square", 62 + offset, at, {peak: peak * 0.22, attack: 0.001, release: 0.14, cutoff: 7000, pan: 0.15,
                                                  sends: {room: 0.3}});
            });
        }
        function hat(at, peak, open, pan) {
            burst(at, peak, open ? 0.3 : 0.045, "highpass", 7600, 0.7, {}, pan);
        }
        function shaker(at, peak) {
            burst(at, peak, 0.05, "highpass", 6000, 0.8, {}, 0.35);
        }
        function ride(at, peak) {
            burst(at, peak, 0.32, "bandpass", 6200, 1.6, {room: 0.15}, 0.3);
        }
        function crash(at, peak) {
            burst(at, peak, 2, "highpass", 4500, 0.5, {room: 0.35}, -0.2);
        }
        function tom(pitch, at, level, decay) {
            var oscillator = ctx.createOscillator();
            var gain = ctx.createGain();
            oscillator.type = "sine";
            oscillator.frequency.setValueAtTime(hz(pitch) * 1.6, at);
            oscillator.frequency.exponentialRampToValueAtTime(hz(pitch), at + 0.12);
            route(oscillator, [gain], at, envelope(gain, at, 0.7 * level, 0.003, 0.03, decay || 0.4), mix, {room: 0.45});
        }
        // A big drum: a boom and the slap of the skin.
        function drum(pitch, at, level, decay) {
            tom(pitch, at, level * 1.3, decay || 0.9);
            burst(at, 0.3 * level, 0.07, "lowpass", 700, 0.8, {room: 0.4});
        }
        // A glitch: the sound stutters in thirty-seconds, a blip of a random pitch each.
        function glitch(at, length, peak) {
            for (var cut = 0; cut < 8; cut += 1) {
                var when = at + cut * length / 8;
                burst(when, peak * (0.4 + Math.random() * 0.6), length / 20, "bandpass", 600 + Math.random() * 7000, 3, {},
                      Math.random() * 1.4 - 0.7);
                synth("square", 60 + Math.floor(Math.random() * 36), when, {peak: peak * 0.3, attack: 0.001, release: length / 24,
                                                                           cutoff: 6000, pan: Math.random() - 0.5});
            }
        }
        // Noise swelling and opening up into what comes next.
        function riser(at, length, peak) {
            var source = ctx.createBufferSource();
            var filter = ctx.createBiquadFilter();
            var gain = ctx.createGain();
            source.buffer = noise;
            source.loop = true;
            filter.type = "bandpass";
            filter.Q.value = 2.2;
            filter.frequency.setValueAtTime(250, at);
            filter.frequency.exponentialRampToValueAtTime(8000, at + length);
            gain.gain.setValueAtTime(0.0001, at);
            gain.gain.exponentialRampToValueAtTime(peak, at + length);
            gain.gain.exponentialRampToValueAtTime(0.0001, at + length + 0.08);
            route(source, [filter, gain], at, length + 0.08, mix, {room: 0.4});
        }
        // A tune is a list of notes [bar, beat, beats long, pitch]: `voice` plays those of one bar from `at`.
        function play(tune, bar, at, voice) {
            tune.forEach(function (note) {
                if (note[0] === bar) {
                    voice(note[3], at + note[1] * BEAT, note[2] * BEAT);
                }
            });
        }
        // The bar of a tune with an ending in an eight-bar part: its four bars twice, its ending (bar 7) last.
        function tuneBar(s) {
            return s.part.bar < 7 ? s.part.bar % 4 : 7;
        }
        function above(chord, interval) {
            return chord.map(function (pitch) { return pitch + interval; });
        }
        // How far into its part a sixteenth is, from 0 to 1 (for what grows through a part).
        function through(s) {
            return (s.part.bar * 16 + s.tick) / (s.part.bars * 16);
        }

        // --- the pieces: {tempo, form: [[part, bars]], again (where it comes round from), presence, level, room,
        // play(s)} - play(s) is called for every sixteenth: s.at, s.tick (0-15), s.bar (all bars so far),
        // s.part {name, bar, bars, last}.

        var SPY_RIFF = [40, 40, 43, 40, 45, 40, 47, 46];
        var SPY_CHORDS = {intro: [[52, 55, 59, 63]], a: [[52, 55, 59, 63]], b: [[45, 48, 52], [52, 55, 59], [48, 52, 55], [47, 51, 54, 57]],
                          brk: [[52, 55, 59, 63]]};                                          // Em(maj7); Am Em C B7
        var SPY_TUNE = [[0, 0, 0.5, 64], [0, 0.5, 0.5, 67], [0, 1, 1, 71], [0, 2, 0.5, 70], [0, 2.5, 1.5, 69],
                        [1, 0, 0.5, 67], [1, 0.5, 0.5, 64], [1, 1, 2, 66], [1, 3, 1, 64],
                        [2, 0, 0.5, 64], [2, 0.5, 0.5, 67], [2, 1, 1, 71], [2, 2, 0.5, 74], [2, 2.5, 1.5, 72],
                        [3, 0, 1, 71], [3, 1, 1, 67], [3, 2, 2, 64],
                        [7, 0, 1, 76], [7, 1, 1, 75], [7, 2, 2, 76]];
        var SPY_ANSWER = [[0, 2, 0.5, 76], [0, 2.5, 0.5, 74], [0, 3, 1, 71], [1, 2, 0.5, 71], [1, 2.5, 0.5, 72], [1, 3, 1, 71],
                          [2, 2, 0.5, 72], [2, 2.5, 0.5, 71], [2, 3, 1, 67], [3, 2, 0.5, 70], [3, 2.5, 0.5, 71], [3, 3, 1, 75]];
        var spy = {
            tempo: 128, level: 0.68, again: 1,
            form: [["intro", 4], ["a", 8], ["b", 8], ["brk", 4]],
            presence: {intro: 0.5, a: 0.7, b: 1, brk: 0.8},
            play: function (s) {
                var name = s.part.name;
                var chords = SPY_CHORDS[name];
                var chord = chords[s.part.bar % chords.length];
                var shift = name === "b" ? chord[0] - 52 : 0;
                if (s.tick % 2 === 0) {
                    bass(SPY_RIFF[s.tick / 2] + shift, s.at, SIXTEENTH * 1.8, 0.85);
                }
                if (name !== "brk" && s.tick % 2 === 0) {
                    ride(s.at, s.tick % 4 === 0 ? 0.08 : 0.05);
                }
                if (name === "intro") {
                    if (s.part.last && s.tick >= 8) {
                        snare(s.at, 0.2 + (s.tick - 8) * 0.04);
                    }
                    return;
                }
                if (s.tick === 0 || s.tick === 6 || (s.tick === 10 && s.part.bar % 2 === 1)) {
                    kick(s.at, 0.9);
                }
                if (s.tick === 4 || s.tick === 12) {
                    snare(s.at, 0.42);
                }
                if (s.tick === 0) {
                    if (name === "a") {
                        play(SPY_TUNE, tuneBar(s), s.at, function (pitch, at, length) { guitar(pitch, at, length, 1); });
                        organ(chord, s.at, BEAT * 4, 0.7);
                    } else if (name === "b") {
                        play(SPY_ANSWER, s.part.bar % 4, s.at, function (pitch, at, length) { guitar(pitch, at, length, 0.9); });
                        organ(chord, s.at, BEAT * 4, 0.6);
                    } else {
                        crash(s.at, 0.22);
                    }
                }
                if (name === "b" && (s.tick === 6 || s.tick === 14)) {
                    chord.forEach(function (pitch) { brass(pitch + 12, s.at, 0.14, 0.75); });       // the stabs
                }
                if (name === "brk" && s.tick % 4 === 2) {
                    tom(45 - (s.tick / 4) * 3, s.at, 0.8);
                }
                if (name === "brk" && s.part.last && s.tick === 12) {
                    brass(64, s.at, BEAT, 1);
                    brass(67, s.at, BEAT, 1);
                    brass(71, s.at, BEAT, 1);
                }
            }
        };

        var NEON_CHORDS = {intro: [[53, 56, 60], [49, 53, 56], [51, 56, 60], [51, 55, 58]],
                           verse: [[53, 56, 60], [49, 53, 56], [51, 56, 60], [51, 55, 58]],
                           chorus: [[49, 53, 56], [51, 55, 58], [48, 51, 55], [53, 56, 60]],
                           bridge: [[46, 49, 53], [49, 53, 56], [51, 55, 58], [51, 55, 58]]};
        var NEON_TUNE = [[0, 0, 1.5, 68], [0, 1.5, 0.5, 70], [0, 2, 2, 72],
                         [1, 0, 1, 70], [1, 1, 1, 67], [1, 2, 1.5, 70], [1, 3.5, 0.5, 72],
                         [2, 0, 1.5, 72], [2, 1.5, 0.5, 75], [2, 2, 2, 79],
                         [3, 0, 2, 77], [3, 2, 1, 75], [3, 3, 1, 72],
                         [7, 0, 4, 77]];
        var neon = {
            tempo: 100, level: 0.77, again: 1,
            form: [["intro", 4], ["verse", 8], ["chorus", 8], ["bridge", 4], ["chorus", 8]],
            presence: {intro: 0.9, verse: 0.55, chorus: 1, bridge: 0.8},
            play: function (s) {
                var name = s.part.name;
                var chords = NEON_CHORDS[name];
                var chord = chords[s.part.bar % 4];
                if (s.tick === 0) {
                    if (name === "intro") {
                        wash(chord, s.at, 600 + 300 * s.part.bar, 0.9);                     // opening bar by bar
                    } else if (name === "chorus") {
                        wash(chord, s.at, 3000, 0.9);
                    } else {
                        wash(chord, s.at, 1600, 0.9);
                    }
                    if (name === "chorus") {
                        var previous = null;
                        play(NEON_TUNE, tuneBar(s), s.at, function (pitch, at, length) {
                            lead(pitch, at, length, 1, previous);                               // gliding from the last note
                            previous = pitch;
                        });
                        if (s.part.bar === 0) {
                            crash(s.at, 0.3);
                        }
                    }
                }
                if (name !== "intro") {
                    bass(chord[0] - 12 + (s.tick % 2 ? 12 : 0), s.at, SIXTEENTH * 0.9, name === "chorus" ? 0.9 : 0.75);
                }
                if (name === "intro" || name === "bridge") {
                    if (s.tick % 2 === 0) {
                        pluck(chord[(s.tick / 2) % 3] + 24, s.at, s.tick % 4 ? 0.4 : -0.4, 0.7);
                    }
                }
                if (name === "verse" || name === "chorus") {
                    if (s.tick === 0 || s.tick === 8 || s.tick === 14) {
                        kick(s.at, 1);
                    }
                    if (s.tick === 4 || s.tick === 12) {
                        snare(s.at, 0.5, 0.7);                                              // the big eighties snare
                    }
                    if (s.tick % 2 === 0) {
                        hat(s.at, 0.07, false, 0.3);
                    }
                }
                if ((name === "bridge" || s.part.last) && s.tick >= 8 && s.tick % 2 === 0) {
                    tom(50 - (s.tick - 8) * 2, s.at, 0.8);                                  // a fill of toms
                }
                if (name === "intro" && s.part.bar === s.part.bars - 2 && s.tick === 0) {
                    riser(s.at, BEAT * 8, 0.2);
                }
            }
        };

        var WORLD_CHORDS = [[52, 55, 59], [55, 59, 62], [48, 52, 55], [50, 54, 57]];           // Em G C D
        var WORLD_ROOTS = [40, 43, 36, 38];
        var WORLD_BASS = {0: 0, 2: 12, 4: 0, 6: 12, 8: 0, 10: 12, 12: 0, 14: 12, 15: 10};     // sixteenth: steps above the root
        var WORLD_TOMS = {3: 50, 7: 45, 11: 43, 14: 48};
        var WORLD_SPARKLE = [76, 79, 83, 86, 88, 86, 83, 79];
        var WORLD_TUNE = [[0, 0, 0.5, 83], [0, 0.75, 0.25, 81], [0, 1, 0.5, 79], [0, 1.5, 0.5, 76], [0, 2.5, 0.5, 79], [0, 3, 1, 81],
                          [1, 0, 0.5, 83], [1, 0.5, 0.5, 86], [1, 1, 0.5, 83], [1, 1.5, 1, 81], [1, 3, 0.5, 79], [1, 3.5, 0.5, 76],
                          [2, 0, 0.5, 83], [2, 0.75, 0.25, 81], [2, 1, 0.5, 79], [2, 1.5, 0.5, 76], [2, 2.5, 0.5, 74], [2, 3, 1, 76],
                          [3, 0, 0.5, 79], [3, 0.5, 0.5, 81], [3, 1, 0.5, 83], [3, 1.5, 0.5, 86], [3, 2, 2, 88]];
        var world = {
            tempo: 120, level: 0.72, again: 1, room: 3,
            form: [["dawn", 4], ["groove", 8], ["chorus", 8], ["lull", 4], ["build", 4], ["chorus", 8]],
            presence: {dawn: 0.8, groove: 0.65, chorus: 1, lull: 0.7, build: 0.85},
            play: function (s) {
                var name = s.part.name;
                var which = s.part.bar % 4;
                var chord = WORLD_CHORDS[which];
                var root = WORLD_ROOTS[which];
                var chorus = name === "chorus";
                var late = s.part.bar >= s.part.bars / 2;                                  // the second half of the part
                var dancing = chorus || name === "groove" || (name === "build" && late);
                if (name === "build" && s.part.last && s.tick >= 12) {
                    return;                                                                 // a breath before the chorus
                }
                if (s.tick === 0) {
                    if (name !== "groove" && name !== "build") {
                        choir(above(chord, 12), s.at, BEAT * 4, (chorus || name === "lull") ? 0.8 : 1);
                    }
                    if (name === "lull") {
                        strings(chord[0] - 12, s.at, BEAT * 4, 0.6, 0);
                    }
                    if (chorus || name === "lull" || (name === "groove" && late)) {
                        play(WORLD_TUNE, which, s.at, function (pitch, at, length) {
                            whistle(pitch, at, length, name === "lull" ? 0.8 : 1, false);
                            if (chorus) {
                                bow(pitch - 12, at, length, 0.8, -0.2);
                            }
                        });
                    }
                    if (chorus && which === 0) {
                        crash(s.at, 0.26);
                        drum(36, s.at, 0.9);
                    }
                    if (name === "dawn" && s.part.bar === 2) {
                        riser(s.at, BEAT * 8, 0.18);
                    }
                    if (name === "build" && s.part.bar === 0) {
                        riser(s.at, BEAT * 16, 0.24);
                    }
                }
                if (name === "dawn" || name === "lull" || (name === "groove" && !late)) {
                    bells(WORLD_SPARKLE[s.tick % 8], s.at, name === "groove" ? 0.35 : 0.6, s.tick % 2 ? 0.4 : -0.4);
                }
                if (dancing) {
                    if (s.tick % 4 === 0) {
                        kick(s.at, chorus ? 1 : 0.8);                                       // four on the floor
                    }
                    if (WORLD_BASS[s.tick] !== undefined) {
                        bass(root + WORLD_BASS[s.tick], s.at, SIXTEENTH * 1.6, chorus ? 0.85 : 0.6);   // jumping octaves
                    }
                } else if (name === "dawn" && s.part.bar >= 2 && s.tick % 4 === 0) {
                    kick(s.at, 0.5);
                }
                if (name !== "lull" && (name !== "dawn" || s.part.bar >= 1)) {
                    shaker(s.at, s.tick % 2 ? 0.025 : 0.045);
                }
                if ((chorus || name === "groove") && WORLD_TOMS[s.tick]) {
                    tom(WORLD_TOMS[s.tick], s.at, chorus ? 0.6 : 0.4);                       // the tribe's drums
                }
                if (chorus || (name === "groove" && late)) {
                    if (s.tick % 4 === 2) {
                        hat(s.at, chorus ? 0.1 : 0.07, true, -0.25);                         // the disco offbeat
                    }
                    if (s.tick === 4 || s.tick === 12) {
                        clap(s.at, 0.4);
                    }
                }
                if (chorus && (s.tick === 6 || s.tick === 14)) {
                    chord.forEach(function (pitch) { bow(pitch + 12, s.at, SIXTEENTH * 1.5, 0.55, 0.25); });   // the strings' stabs
                }
                if (name === "build") {
                    if (late || s.tick % 2 === 0) {
                        drum(late ? 43 : 38, s.at, 0.3 + 0.6 * through(s), 0.35);           // the drums gather
                    }
                    if (s.part.last && s.tick >= 8) {
                        snare(s.at, 0.2 + (s.tick - 8) * 0.06);
                    }
                }
            }
        };

        var CITY_ROOTS = [38, 34, 43, 45];                                                     // D B-flat G A
        var CITY_CHORDS = [[62, 65, 69], [58, 62, 65], [58, 62, 67], [57, 61, 64]];
        var CITY_RIFF = [0, 0, 12, 0, 0, 3, 0, 5, 0, 0, 12, 0, 7, 0, 6, 5];
        var CITY_TUNE = [[0, 0, 0.75, 74], [0, 0.75, 0.75, 77], [0, 1.5, 0.5, 81], [0, 2, 0.75, 79], [0, 2.75, 0.75, 77], [0, 3.5, 0.5, 76],
                         [1, 0, 1.5, 74], [1, 1.5, 0.5, 69], [1, 2, 1, 70], [1, 3, 1, 72],
                         [2, 0, 0.75, 74], [2, 0.75, 0.75, 77], [2, 1.5, 0.5, 81], [2, 2, 1, 84], [2, 3, 0.5, 82], [2, 3.5, 0.5, 81],
                         [3, 0, 2, 81], [3, 2, 0.5, 79], [3, 2.5, 0.5, 77], [3, 3, 1, 73],
                         [7, 0, 1, 76], [7, 1, 1, 77], [7, 2, 2, 73]];
        var city = {
            tempo: 124, level: 0.8, again: 1,
            form: [["intro", 4], ["verse", 8], ["build", 4], ["drop", 8], ["breakdown", 8], ["build", 4], ["peak", 8]],
            presence: {intro: 0.7, verse: 0.6, build: 0.85, drop: 1, breakdown: 0.55, peak: 1},
            play: function (s) {
                var name = s.part.name;
                var which = s.part.bar % 4;
                var root = CITY_ROOTS[which];
                var chord = CITY_CHORDS[which];
                var full = name === "drop" || name === "peak";
                var rise = through(s);
                var arpeggio = name === "intro" ? s.tick % 2 === 0 : (name !== "breakdown" || s.part.bar >= 6);
                if (name === "build" && s.part.last && s.tick >= 12) {
                    return;                                                                 // the silence before the drop
                }
                if (s.tick === 0) {
                    if (name === "intro") {
                        wash(chord, s.at, 500 + 1200 * rise, 0.5);                          // opening through the intro
                    } else if (name === "breakdown") {
                        wash(chord, s.at, 2200, 0.7);
                    } else if (full) {
                        wash(chord, s.at, 2600, 0.8);
                    } else {
                        wash(chord, s.at, 1300, 0.5);
                    }
                    if (full || name === "breakdown" || name === "intro") {
                        boom(root, s.at, BEAT * (name === "breakdown" ? 4 : 2.5), full ? 1 : 0.35);   // the depth
                    }
                    if (full) {
                        var previous = null;
                        play(CITY_TUNE, tuneBar(s), s.at, function (pitch, at, length) {
                            scream(pitch, at, length, 1, previous);
                            if (name === "peak") {
                                bells(pitch + 12, at, 0.5, 0.3);                                  // and the heights
                            }
                            previous = pitch;
                        });
                        if (which === 0 && (s.part.bar === 0 || name === "peak")) {
                            crash(s.at, 0.3);
                        }
                    } else if (name === "breakdown" || (name === "verse" && s.part.bar >= 4)) {
                        play(CITY_TUNE, tuneBar(s), s.at, function (pitch, at, length) {
                            bells(pitch, at, name === "breakdown" ? 0.9 : 0.5, 0.2);            // the tune, high and soft
                        });
                    }
                    if (name === "intro" && s.part.bar === 2) {
                        riser(s.at, BEAT * 8, 0.16);
                    }
                    if (name === "build" && s.part.bar === 0) {
                        riser(s.at, BEAT * 16, 0.26);
                    }
                }
                // the bass: none in the intro and the breakdown, eighths in the verse, sixteenths opening up after
                if (name === "verse" && s.tick % 2 === 0) {
                    grit(root + CITY_RIFF[s.tick], s.at, SIXTEENTH * 1.8, 0.7, s.tick % 4 === 0 ? 1500 : 900);
                } else if (name === "build") {
                    grit(root + CITY_RIFF[s.tick], s.at, SIXTEENTH * 0.9, 0.85, 400 + 2800 * rise);
                } else if (full) {
                    grit(root + CITY_RIFF[s.tick], s.at, SIXTEENTH * 0.9, 1, s.tick % 4 === 0 ? 2400 : 1300);
                }
                if (arpeggio) {
                    var level;
                    if (name === "intro") {
                        level = 0.35 + 0.35 * rise;                                          // growing through the intro
                    } else if (full) {
                        level = 0.55;
                    } else {
                        level = 0.45;
                    }
                    pluck([chord[0], chord[1], chord[2], chord[0] + 12][s.tick % 4] + 12, s.at, s.tick % 2 ? 0.45 : -0.45, level);
                }
                if (name === "intro") {
                    if (s.part.bar === 3) {
                        hat(s.at, 0.02 + s.tick * 0.004, false, 0.3);
                    }
                    return;
                }
                if (name === "breakdown") {
                    if (s.part.bar >= 4 && (s.tick === 0 || s.tick === 8)) {
                        kick(s.at, 0.45, true);                                                 // a heartbeat
                    }
                    return;
                }
                if (name === "build") {
                    if (s.part.bar < 3 && s.tick % 4 === 0) {
                        kick(s.at, 0.9);
                    }
                    if (s.tick % [4, 2, 1, 1][s.part.bar] === 0) {
                        snare(s.at, 0.12 + 0.35 * rise, 0.3);                                  // the roll tightening
                    }
                    hat(s.at, 0.03 + 0.05 * rise, false, 0.3);
                    return;
                }
                if (name === "peak") {
                    if (s.tick % 4 === 0) {
                        kick(s.at, 1);                                                          // four on the floor
                    }
                } else if (s.tick === 0 || s.tick === 8 || s.tick === 10 || (s.tick === 3 && s.part.bar % 2 === 1)) {
                    kick(s.at, full ? 1 : 0.8);
                }
                if (s.tick === 4 || s.tick === 12) {
                    snare(s.at, full ? 0.45 : 0.38, 0.3);
                    if (full) {
                        clang(s.at, 0.4);
                        clap(s.at, 0.35);
                    }
                }
                if (name === "peak" && s.tick % 4 === 2) {
                    hat(s.at, 0.11, true, -0.25);                                              // the disco offbeat
                } else if (s.tick % 4 === 2) {
                    hat(s.at, full ? 0.09 : 0.06, full && s.tick === 14, 0.3);
                } else {
                    hat(s.at, full ? 0.05 : 0.035, false, 0.3);
                }
                if (full && s.tick === 12 && (s.part.last || (name === "peak" && s.part.bar === 3))) {
                    glitch(s.at, BEAT, 0.3);
                }
            }
        };

        var LEGEND_CHORDS = [[50, 53, 57], [48, 52, 55], [46, 50, 53], [45, 49, 52],
                             [50, 53, 57], [48, 52, 55], [46, 50, 53], [50, 53, 57]];         // Dm C B-flat A Dm C B-flat Dm
        var TRIUMPH_CHORDS = [[50, 54, 57], [45, 49, 52], [43, 47, 50], [45, 49, 52],
                              [50, 54, 57], [45, 49, 52], [43, 47, 50], [50, 54, 57]];        // D A G A D A G D
        var LEGEND_TUNE = [[0, 0, 0.5, 69], [0, 0.5, 0.5, 74], [0, 1, 0.5, 76], [0, 1.5, 1, 77], [0, 2.5, 0.5, 76], [0, 3, 1, 74],
                           [1, 0, 0.5, 72], [1, 0.5, 0.5, 74], [1, 1, 0.5, 76], [1, 1.5, 1, 79], [1, 2.5, 0.5, 77], [1, 3, 1, 76],
                           [2, 0, 0.5, 77], [2, 0.5, 0.5, 79], [2, 1, 0.5, 81], [2, 1.5, 1, 86], [2, 2.5, 0.5, 84], [2, 3, 0.5, 82],
                           [2, 3.5, 0.5, 81],
                           [3, 0, 1.5, 79], [3, 1.5, 0.5, 77], [3, 2, 1, 76], [3, 3, 1, 73],
                           [7, 0, 0.5, 81], [7, 0.5, 0.5, 79], [7, 1, 0.5, 77], [7, 1.5, 0.5, 76], [7, 2, 2, 74]];
        var BATTLE_CHORDS = [[50, 53, 57], [48, 52, 55], [46, 50, 53], [45, 49, 52]];        // Dm C B-flat A
        var BATTLE_TUNE = [[0, 0, 0.75, 69], [0, 0.75, 0.25, 74], [0, 1, 0.75, 76], [0, 1.75, 0.25, 77], [0, 2, 2, 81],
                           [1, 0, 0.75, 79], [1, 0.75, 0.25, 77], [1, 1, 1, 76], [1, 2, 1, 72], [1, 3, 1, 76],
                           [2, 0, 0.75, 77], [2, 0.75, 0.25, 76], [2, 1, 1, 74], [2, 2, 1, 81], [2, 3, 1, 86],
                           [3, 0, 3, 85], [3, 3, 1, 81]];
        // The theme in the major: F, C and B-flat a semitone up.
        function major(pitch) {
            return pitch + ([5, 0, 10].indexOf(pitch % 12) >= 0 ? 1 : 0);
        }
        var legend = {
            tempo: 122, level: 0.6, again: 1, room: 3,
            form: [["fanfare", 4], ["theme", 8], ["battle", 8], ["lull", 4], ["triumph", 8]],
            presence: {fanfare: 0.9, theme: 0.75, battle: 0.9, lull: 0.6, triumph: 1},
            play: function (s) {
                var name = s.part.name;
                var triumph = name === "triumph";
                var chord;
                if (name === "fanfare" || name === "battle") {
                    chord = BATTLE_CHORDS[s.part.bar % 4];
                } else if (triumph) {
                    chord = TRIUMPH_CHORDS[s.part.bar];
                } else {
                    chord = LEGEND_CHORDS[s.part.bar];                                      // the theme and the lull
                }
                var root = chord[0] - 12;
                var ladder = [chord[0], chord[1], chord[2], chord[0] + 12, chord[1] + 12, chord[2] + 12, chord[0] + 24, chord[2] + 12];
                if (s.tick === 0) {
                    if ((s.part.bar === 0 && name !== "lull") || (triumph && s.part.bar === 4)) {
                        crash(s.at, 0.3);
                    }
                    if (name === "fanfare" || (name !== "lull" && s.part.bar % 4 === 0)) {
                        timpani(root, s.at, 1);
                    }
                    if (name === "fanfare") {
                        chord.forEach(function (pitch) { brass(pitch + 12, s.at, BEAT * 0.7, 0.9); });      // the orchestra's hit
                        if (s.part.bar === 2) {
                            riser(s.at, BEAT * 8, 0.18);
                        }
                    } else if (name === "theme" || triumph) {
                        play(LEGEND_TUNE, tuneBar(s), s.at, function (pitch, at, length) {
                            var note = triumph ? major(pitch) : pitch;
                            brass(note - 12, at, length, triumph ? 1 : 0.85, 0.1);
                            bow(note, at, length, 0.9, -0.15);
                            if (triumph) {
                                whistle(note + 12, at, length, 0.5, false);
                            }
                        });
                        if (triumph || s.part.bar >= 4) {
                            choir(above(chord, 12), s.at, BEAT * 4, triumph ? 1 : 0.7);
                        }
                    } else if (name === "battle") {
                        play(BATTLE_TUNE, s.part.bar % 4, s.at, function (pitch, at, length) {
                            brass(pitch - 12, at, length, 1.1, 0.1);
                            bow(pitch, at, length, 0.8, -0.15);
                        });
                        if (s.part.bar >= 4) {
                            choir(above(chord, 12), s.at, BEAT * 4, 1);
                        }
                    } else {
                        choir(above(chord, 12), s.at, BEAT * 4, 0.7);
                        strings(chord[0], s.at, BEAT * 4, 0.6, -0.2);
                        play(LEGEND_TUNE, s.part.bar, s.at, function (pitch, at, length) { whistle(pitch, at, length, 0.9, length >= BEAT); });
                        if (s.part.bar === 2) {
                            riser(s.at, BEAT * 8, 0.2);
                        }
                    }
                }
                if (name === "fanfare") {
                    bow(chord[0] + 12, s.at, SIXTEENTH * 0.8, 0.25 + 0.45 * through(s), 0.3);  // the strings tremble, louder and louder
                    if (s.part.bar >= 2 && s.tick % 4 === 0) {
                        kick(s.at, 0.8);
                    }
                    if (s.part.last && s.tick >= 8) {
                        timpani(root, s.at, 0.3 + (s.tick - 8) * 0.08);
                    }
                    if (s.part.last && s.tick === 12) {
                        sweep(chord, s.at, BEAT, 0.6);
                    }
                    return;
                }
                if (name === "lull") {
                    if (s.tick % 2 === 0) {
                        harp(ladder[s.tick / 2], s.at, 0.6, s.tick % 4 ? 0.35 : -0.35);
                    } else {
                        hat(s.at, 0.025, false, 0.3);
                    }
                    if (s.part.last && s.tick >= 12) {
                        snare(s.at, 0.3 + (s.tick - 12) * 0.05);
                    }
                    return;
                }
                // the dance: four on the floor, claps, the open hat between the beats, a bass in octaves
                if (s.tick % 4 === 0) {
                    kick(s.at, name === "theme" ? 0.85 : 1);
                }
                if (s.tick === 4 || s.tick === 12) {
                    snare(s.at, name === "battle" ? 0.4 : 0.3, 0.35);
                    clap(s.at, 0.35);
                }
                if (s.tick % 4 === 2) {
                    hat(s.at, 0.1, true, -0.25);
                } else if (s.tick % 2 === 1) {
                    hat(s.at, 0.03, false, 0.3);
                }
                if (s.tick % 2 === 0) {
                    bass(root + ((s.tick / 2) % 2 ? 12 : 0), s.at, SIXTEENTH * 1.6, name === "theme" ? 0.65 : 0.8);
                }
                if (name === "battle") {
                    bow([chord[0], chord[2], chord[0] + 12, chord[2]][s.tick % 4], s.at, SIXTEENTH * 0.9, 0.55, 0.3);   // the strings drive
                    if (s.tick === 6 || s.tick === 14) {
                        tom(43, s.at, 0.8);
                    }
                } else if (triumph || s.part.bar >= 4) {
                    harp(ladder[s.tick % 8] + 12, s.at, 0.3, s.tick % 2 ? 0.4 : -0.4);              // glitter
                }
                if (s.part.last && s.tick === 12) {
                    sweep(chord, s.at, BEAT, 0.6);                                                    // into what comes
                }
            }
        };

        // How many bars a form lasts, all its parts together.
        function barsOf(form) {
            return form.reduce(function (sum, entry) { return sum + entry[1]; }, 0);
        }

        var number = Number.isInteger(choice) && choice >= 1 && choice <= KEYS.length ? choice : 1;
        var score = [spy, neon, world, city, legend][number - 1];
        BEAT = 60 / score.tempo;
        SIXTEENTH = BEAT / 4;
        drive.gain.value = score.level;
        room.buffer = impulse(score.room || 2.6);
        echo.delayTime.value = BEAT * 0.75;
        var firstBars = barsOf(score.form);
        var round = score.form.slice(score.again);
        var roundBars = barsOf(round);
        var next = 0;
        var step = 0;
        var timer = null;

        // The part a bar belongs to: the first pass whole, after it round and round from `again`.
        function part(bar) {
            var form = bar < firstBars ? score.form : round;
            var position = bar < firstBars ? bar : (bar - firstBars) % roundBars;
            var start = 0;
            for (var i = 0; i < form.length; i += 1) {
                var bars = form[i][1];
                if (position < start + bars) {
                    return {name: form[i][0], bar: position - start, bars: bars, last: position - start === bars - 1};
                }
                start += bars;
            }
            return {name: form[0][0], bar: 0, bars: form[0][1], last: false};
        }
        function schedule() {
            if (next < ctx.currentTime) {
                next = ctx.currentTime + 0.05;  // the page stood still (a slow phone): go on from now, play no flood
            }
            while (next < ctx.currentTime + 0.4) {
                var bar = Math.floor(step / 16);
                var now = part(bar);
                if (step % 16 === 0) {
                    stage.gain.setTargetAtTime(score.presence[now.name] || 1, next, 0.35);
                }
                score.play({at: next, tick: step % 16, bar: bar, part: now});
                next += SIXTEENTH;
                step += 1;
            }
        }
        return {
            start: function () {
                window.JellyscopeYearMusic.playing = number;
                ctx.resume();
                next = ctx.currentTime + 0.1;
                master.gain.setValueAtTime(0.0001, ctx.currentTime);
                master.gain.exponentialRampToValueAtTime(0.85, ctx.currentTime + 1.5);
                schedule();
                timer = window.setInterval(schedule, 100);  // while suspended its clock stands, so nothing piles up
            },
            pause: function () { ctx.suspend(); },
            resume: function () { ctx.resume(); },
            // Another piece takes over: this one fades out in a moment and lets its sound go.
            stop: function () {
                window.clearInterval(timer);
                master.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.08);
                window.setTimeout(function () { ctx.close(); }, 400);
            }
        };
    }

    window.JellyscopeYearMusic = {make: make, pieces: KEYS.length, keys: KEYS, playing: 0};
})();
