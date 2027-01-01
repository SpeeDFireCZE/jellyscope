/* The Year in review as a story (templates/year.html, web/users.py).

   The page holds every slide one under another - readable without this script. Here they become a story: one slide
   on the whole screen (the slide's own entrance covers the one leaving, which stays below it until then; the bar
   and the buttons turn dark on a light slide), a bar of segments at the top, buttons for the sound, the browser's
   full screen where it has one, pause and close. The intro waits for Start: a browser lets a page play sound only
   after a tap, so the countdown, the music and the story begin with it (an arrow or a tap starts it too).

   The next slide comes by a tap on the right two thirds (a swipe to the left, the right arrow, the space bar), the
   previous one by a tap on the left third (a swipe to the right, the left arrow), Escape and the cross go back where
   the story came from (data-back). The story goes on by itself when the current segment of the bar fills up (a CSS
   animation as long as --year-step), so the bar and the pace never part; holding a finger or the mouse holds it,
   the pause button stops it and the music (WCAG 2.2.2). Numbers count up, the parts of a slide come in one by one
   (CSS). With "reduce motion" nothing moves and the story waits for the person - play lets it go on by itself.

   The music comes from static/js/year-music.js (Web Audio, pieces of its own - no file, nobody's licence): every
   start plays one at random, never the one played last time. The Music switch under the Start ticket and the
   speaker among the buttons turn it off and on - one choice, kept in this browser (localStorage; without it, on
   this page only). In dev only (the page lists the pieces' names, jellyscope/devtools.py) ?music=N plays the N-th
   and the Music button switches to another for this time.

   The summary is a picture (a canvas of 1080 x 1920, the story's shape) drawn from the summary slide's data-* and
   the posters of the top titles (from this server). The last slide shows that very canvas - what is saved and
   shared is what was on the screen. It is drawn as the summary comes, because a browser lets a page share only
   right after a tap; refused anyway, the picture downloads instead. Nothing leaves the browser but by the
   person's own hand.

   The texts come from the page (data-label-* in the reader's language). */
(function () {
    "use strict";

    var story = document.querySelector(".year-story");
    var slides = story ? Array.prototype.slice.call(story.querySelectorAll(".year-slide")) : [];
    // A browser that does not know `inset` (a TV of 2021 or 2022) would show an empty screen instead of the story: there
    // the page stays as it came, a column of cards.
    if (!slides.length || !(window.CSS && CSS.supports && CSS.supports("inset", "0px"))) {
        return;
    }
    var reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var STEP = 6000;            // ms on a slide
    var LONG_STEP = 9000;       // ms on a slide with a list to read
    var LONG = ["top_movies", "top_series", "others"];
    var COUNT_UP = 900;         // ms of a number counting up
    var COUNT_AFTER = 350;      // ms - it starts counting when its slide has come in
    var LEAVE = 950;            // ms the leaving slide stays below the entering one (the longest entrance)
    var SWIPE = 50;             // px of a swipe
    var TAP = 250;              // ms - a longer press only holds the story
    var SOUND_KEY = "jellyscope-year-sound";
    var MUSIC_KEY = "jellyscope-year-music";
    var ICONS = {
        play: "M8 5l11 7-11 7z",
        sound: "M4 9v6h4l5 4V5L8 9zM16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12",
        mute: "M4 9v6h4l5 4V5L8 9zM17 9.5l5 5M22 9.5l-5 5",
        full: "M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5",
        note: "M9 18V6l11-2v12M9 18a2.5 2.5 0 1 1-2.5-2.5A2.5 2.5 0 0 1 9 18zM20 16a2.5 2.5 0 1 1-2.5-2.5A2.5 2.5 0 0 1 20 16z",
        save: "M12 4v11M7 10l5 5 5-5M5 20h14",
        share: "M12 15V4M7 8l5-5 5 5M5 12v8h14v-8"
    };
    var index = -1;
    var started = false;
    var playing = !reduced;
    var holding = false;
    var press = null;
    var leaving = null;
    var music = null;
    var soundChoice = null;     // the choice made on this page - it holds where the browser keeps no storage

    function element(tag, className, text) {
        var node = document.createElement(tag);
        if (className) {
            node.className = className;
        }
        if (text) {
            node.textContent = text;
        }
        return node;
    }

    function icon(path, filled) {
        var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        var line = document.createElementNS("http://www.w3.org/2000/svg", "path");
        svg.setAttribute("viewBox", "0 0 24 24");
        svg.setAttribute("aria-hidden", "true");
        line.setAttribute("d", path);
        line.setAttribute("fill", filled ? "currentColor" : "none");
        line.setAttribute("stroke", "currentColor");
        line.setAttribute("stroke-width", "2.2");
        line.setAttribute("stroke-linecap", "round");
        line.setAttribute("stroke-linejoin", "round");
        svg.appendChild(line);
        return svg;
    }

    function button(className, text) {
        var node = element("button", className, text);
        node.type = "button";
        return node;
    }

    function labelled(className, path, label) {
        var node = button(className);
        node.appendChild(icon(path));
        node.appendChild(document.createTextNode(label || ""));
        return node;
    }

    function soundOn() {
        if (soundChoice !== null) {
            return soundChoice;
        }
        try {
            return window.localStorage.getItem(SOUND_KEY) !== "off";
        } catch (error) {
            return true;                        // storage closed (a private window): sound as by default
        }
    }

    function rememberSound(on) {
        soundChoice = on;
        remember(SOUND_KEY, on ? "on" : "off");
    }

    function remember(key, value) {
        try {
            window.localStorage.setItem(key, value);
        } catch (error) {
            // a private window: the choice holds only on this page
        }
    }

    // The piece of music: any but the one played last time (kept by its name, so a new order of the pieces keeps it) -
    // every start sounds different. In dev (the names are on the page) ?music=N plays the N-th, to try one.
    function firstPiece() {
        var all = window.JellyscopeYearMusic;
        if (!all) {
            return 1;
        }
        if (story.dataset.musicNames) {
            var asked = Number(new URLSearchParams(window.location.search).get("music"));
            if (Number.isInteger(asked) && asked >= 1 && asked <= all.pieces) {
                return asked;
            }
        }
        var last = "";
        try {
            last = window.localStorage.getItem(MUSIC_KEY) || "";
        } catch (error) {
            // storage closed (a private window): any piece may come
        }
        var others = all.keys.filter(function (key) { return key !== last; });
        return all.keys.indexOf(others[Math.floor(Math.random() * others.length)]) + 1;
    }
    var piece = firstPiece();

    function startMusic() {
        if (!started || !soundOn()) {
            return;
        }
        if (!music) {
            try {
                music = window.JellyscopeYearMusic ? window.JellyscopeYearMusic.make(piece) : null;   // year-music.js
            } catch (error) {
                music = null;                   // no sound to be had (the browser refused it): the story goes on silent
            }
            if (music) {
                remember(MUSIC_KEY, window.JellyscopeYearMusic.keys[piece - 1]);   // the next start plays another
                music.start();
                if (!playing) {
                    music.pause();              // the story waits for Play (reduced motion) - and so does its music
                }
            }
        } else if (playing) {
            music.resume();
        }
    }

    // --- the frame: the bar of segments, the buttons, the announcement for a screen reader ---
    var bar = element("div", "year-bar");
    bar.setAttribute("aria-hidden", "true");
    var segments = slides.map(function (slide) {
        var segment = element("span", "year-segment");
        var long = LONG.indexOf(slide.dataset.slide) >= 0;
        segment.style.setProperty("--year-step", (long ? LONG_STEP : STEP) + "ms");
        segment.appendChild(element("span", "year-segment-fill"));
        bar.appendChild(segment);
        return segment;
    });
    var controls = element("div", "year-controls");
    var sound = button("year-button year-sound");
    sound.setAttribute("aria-label", story.dataset.labelSound || "");
    sound.addEventListener("click", toggleSound);
    controls.appendChild(sound);
    // The Music button: a note over a native choice of the pieces (the phone's own picker), switching at once.
    var names = (story.dataset.musicNames || "").split("|");    // in dev only (jellyscope/devtools.py)
    if (window.JellyscopeYearMusic && names.length > 1) {
        var choice = element("label", "year-button year-music-choice");
        var pick = element("select");
        pick.setAttribute("aria-label", story.dataset.labelMusic || "");
        names.forEach(function (title, number) {
            var option = element("option", "", title);
            option.value = String(number + 1);
            pick.appendChild(option);
        });
        pick.value = String(piece);
        pick.addEventListener("change", function () {
            piece = Number(pick.value);
            rememberSound(true);                // choosing music means wanting to hear it
            showSound();
            if (music) {
                music.stop();
                music = null;
            }
            startMusic();
        });
        choice.appendChild(icon(ICONS.note));
        choice.appendChild(pick);
        controls.appendChild(choice);
    }
    // The browser's full screen (no address bar) where it has one - not in the installed app, which has no bar.
    if (document.fullscreenEnabled && !window.matchMedia("(display-mode: standalone)").matches) {
        var full = button("year-button year-fullscreen");
        full.setAttribute("aria-label", story.dataset.labelFullscreen || "");
        full.setAttribute("aria-pressed", "false");
        document.addEventListener("fullscreenchange", function () {
            full.setAttribute("aria-pressed", document.fullscreenElement ? "true" : "false");
        });
        full.appendChild(icon(ICONS.full));
        full.addEventListener("click", function () {
            var asked = document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen();
            if (asked && asked.catch) {
                asked.catch(function () {});    // refused: the story stays as it is
            }
        });
        controls.appendChild(full);
    }
    var pause = button("year-button year-pause");
    var close = button("year-button year-close", "×");
    close.setAttribute("aria-label", story.dataset.labelClose || "");
    controls.appendChild(pause);
    controls.appendChild(close);
    var live = element("p", "visually-hidden");
    live.setAttribute("aria-live", "polite");
    story.prepend(bar, controls, live);
    // A slide taller than the screen scrolls - a keyboard reaches it too (up and down; left and right change slides).
    slides.forEach(function (slide) {
        var heading = slide.querySelector("h1, h2");
        slide.tabIndex = 0;
        slide.setAttribute("role", "region");
        slide.setAttribute("aria-label", heading ? heading.textContent.trim() : slide.dataset.slide);
    });
    story.classList.add("year-story-on");
    document.body.classList.add("year-body-on");
    // Start, as a cinema ticket: the main part says what it is, the stub carries the play mark and tears off.
    var startButton = button("year-start");
    startButton.setAttribute("aria-label", story.dataset.labelStart || "");
    var ticket = element("span", "year-start-ticket");
    var ticketMain = element("span", "year-start-main");
    var introLabel = slides[0].querySelector(".year-intro-label");
    var introYear = slides[0].querySelector(".year-title");
    ticketMain.appendChild(element("span", "year-start-label", story.dataset.labelStart));
    ticketMain.appendChild(element("span", "year-start-line", [introLabel, introYear].map(function (node) {
        return node ? node.textContent.trim() : "";
    }).join(" ").trim()));
    var ticketStub = element("span", "year-start-stub");
    ticketStub.appendChild(icon(ICONS.play, true));
    ticket.appendChild(ticketMain);
    ticket.appendChild(ticketStub);
    startButton.appendChild(ticket);
    slides[0].appendChild(startButton);
    // Music or none, chosen before the story starts: a switch under the ticket, the same choice as the speaker.
    var musicSwitch = button("year-start-music");
    musicSwitch.setAttribute("role", "switch");
    musicSwitch.appendChild(icon(ICONS.note));
    musicSwitch.appendChild(element("span", "year-start-music-name", story.dataset.labelMusic || ""));
    musicSwitch.appendChild(element("span", "year-start-music-track"));
    musicSwitch.addEventListener("click", toggleSound);
    slides[0].appendChild(musicSwitch);

    function toggleSound() {
        var on = !soundOn();
        rememberSound(on);
        showSound();
        if (on) {
            startMusic();
        } else if (music) {
            music.pause();
        }
    }

    function showSound() {
        var on = soundOn();
        sound.setAttribute("aria-pressed", on ? "true" : "false");
        sound.textContent = "";
        sound.appendChild(icon(on ? ICONS.sound : ICONS.mute));
        musicSwitch.setAttribute("aria-checked", on ? "true" : "false");
    }

    function showPause() {
        pause.textContent = playing ? "❚❚" : "▶";
        pause.setAttribute("aria-label", (playing ? story.dataset.labelPause : story.dataset.labelPlay) || "");
        story.classList.toggle("year-paused", !started || !playing || holding || document.hidden);
    }

    // Start: the countdown runs (CSS on .year-started), the bar fills, the music plays.
    function start() {
        if (started) {
            return;
        }
        started = true;
        story.classList.add("year-started");
        startButton.classList.add("is-torn");          // the stub tears off, the ticket goes (CSS)
        startButton.disabled = true;
        musicSwitch.remove();                           // the sound stays at the speaker among the buttons
        slides[index].focus({preventScroll: true});    // the focused ticket goes: a reader stays on the slide
        window.setTimeout(function () { startButton.remove(); }, reduced ? 0 : 700);
        showPause();
        startMusic();
    }

    // A number counts up to the value the page wrote; the words around it stay as the server declined them.
    function countUp(slide) {
        if (reduced) {
            return;
        }
        var format = new Intl.NumberFormat(document.documentElement.lang || undefined);
        slide.querySelectorAll("[data-count]").forEach(function (node) {
            var target = Number(node.dataset.count);
            var shown = node.dataset.shown;
            var text = node.textContent;
            if (!shown || !isFinite(target) || text.indexOf(shown) < 0) {
                return;                         // no number to count, or it is still counting from before
            }
            var begin = performance.now() + COUNT_AFTER;
            function frame(now) {
                var done = Math.max(0, Math.min(1, (now - begin) / COUNT_UP));
                var value = Math.round(target * (1 - Math.pow(1 - done, 3)));
                node.textContent = done < 1 ? text.replace(shown, format.format(value)) : text;
                if (done < 1) {
                    window.requestAnimationFrame(frame);
                }
            }
            window.requestAnimationFrame(frame);
        });
    }

    function show(next) {
        next = Math.max(0, Math.min(slides.length - 1, next));
        if (next === index) {
            return;
        }
        if (leaving) {
            window.clearTimeout(leaving.timer);
            leaving.slide.classList.remove("is-leaving");
        }
        leaving = index >= 0 ? {slide: slides[index]} : null;
        index = next;
        slides.forEach(function (slide, number) {
            slide.classList.toggle("is-active", number === index);
        });
        if (leaving) {
            leaving.slide.classList.add("is-leaving");
            leaving.timer = window.setTimeout(function () {
                leaving.slide.classList.remove("is-leaving");
                leaving = null;
            }, LEAVE);
        }
        story.classList.toggle("year-on-light", slides[index].dataset.tone === "light");
        segments.forEach(function (segment, number) {
            segment.classList.toggle("is-done", number < index);
            segment.classList.toggle("is-current", number === index);
        });
        var heading = slides[index].querySelector("h1, h2");
        live.textContent = heading ? heading.textContent.trim() : "";
        countUp(slides[index]);
        if (slides[index] === summary) {
            prepare();
        }
    }

    function leave() {
        if (music) {
            music.pause();
        }
        window.location.href = story.dataset.back || "/";
    }

    // The end of a press (a tap, a swipe or a hold): the story goes on again, unless it is paused.
    function endPress() {
        press = null;
        holding = false;
        showPause();
    }

    bar.addEventListener("animationend", function (event) {
        if (event.target.parentNode === segments[index]) {
            show(index + 1);
        }
    });
    startButton.addEventListener("click", start);
    pause.addEventListener("click", function () {
        playing = !playing;
        showPause();
        if (music) {
            if (playing && soundOn()) {
                music.resume();
            } else {
                music.pause();
            }
        }
    });
    close.addEventListener("click", leave);
    // A hidden tab: the bar stands still, so does the music. The browser holds only what is drawn, not the time of an
    // animation: a segment left half full was over on the way back and the slide turned at once. The question about
    // the bar's width makes the browser take the pause in now - a hidden page draws nothing more.
    document.addEventListener("visibilitychange", function () {
        showPause();
        bar.getBoundingClientRect();
        if (music && document.hidden) {
            music.pause();
        } else if (music && playing && soundOn()) {
            music.resume();
        }
    });

    document.addEventListener("keydown", function (event) {
        if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) {
            return;                             // Alt+arrow is the browser's back and forward
        }
        var onControl = event.target.closest && event.target.closest("button, a, input, select, textarea");
        if (event.key === "ArrowRight" || (event.key === " " && !onControl)) {
            event.preventDefault();
            start();
            show(index + 1);
        } else if (event.key === "ArrowLeft") {
            event.preventDefault();
            start();
            show(index - 1);
        } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();             // a slide taller than the screen: the focus need not be on it
            slides[index].scrollBy(0, event.key === "ArrowDown" ? 60 : -60);
        } else if (event.key === "Escape") {
            leave();
        }
    });

    // A tap, a swipe or a hold - not on the buttons of the story.
    story.addEventListener("pointerdown", function (event) {
        if (event.button > 0 || event.target.closest("button, a, select, .year-controls")) {     // the Music choice too
            return;
        }
        press = {x: event.clientX, at: Date.now()};
        holding = true;
        showPause();
        try {
            story.setPointerCapture(event.pointerId);   // the release outside the story still comes here
        } catch (error) {
            // an old browser: the release outside the story ends the hold at the next press
        }
    });
    // After a finger's tap the browser sends a click to what lies under the finger by then: with "reduce motion" the
    // next slide is there at once, and its Save as image was pressed.
    var turned = 0;
    story.addEventListener("click", function (event) {
        if (Date.now() - turned < 300) {
            event.preventDefault();
            event.stopPropagation();
        }
    }, true);
    story.addEventListener("pointerup", function (event) {
        if (!press) {
            return;
        }
        turned = Date.now();
        var moved = event.clientX - press.x;
        var tap = Date.now() - press.at <= TAP;
        var box = story.getBoundingClientRect();
        endPress();
        if (Math.abs(moved) > SWIPE) {
            start();
            show(index + (moved < 0 ? 1 : -1));
        } else if (tap) {
            start();
            show(index + (event.clientX - box.left < box.width / 3 ? -1 : 1));
        }
    });
    story.addEventListener("pointercancel", endPress);  // the browser took the finger over (a scroll of a long slide)

    // --- the summary as a picture ---
    var summary = story.querySelector("[data-slide='summary']");
    var fileName = summary ? "jellyscope-" + summary.dataset.year + ".png" : "";
    var actions = null;
    var ready = null;           // the picture being drawn (a promise of its PNG)
    var drawn = null;           // the picture, once drawn
    var DISPLAY = "'Roboto Condensed', 'sans-serif-condensed', 'Avenir Next Condensed', 'Bahnschrift Condensed', " +
        "'Arial Narrow', 'Liberation Sans Narrow', sans-serif";
    var TEXT = "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif";

    function fit(context, text, width) {
        if (context.measureText(text).width <= width) {
            return text;
        }
        var cut = text;
        while (cut.length > 1 && context.measureText(cut + "…").width > width) {
            cut = cut.slice(0, -1);
        }
        return cut + "…";
    }

    function poster(address) {
        return new Promise(function (done) {
            if (!address) {
                done(null);
                return;
            }
            var image = new Image();
            image.crossOrigin = "anonymous";    // a poster from elsewhere without leave would spoil the canvas
            image.onload = function () { done(image); };
            image.onerror = function () { done(null); };
            image.src = address;
        });
    }

    function titles(selector) {
        return Array.prototype.slice.call(summary.querySelectorAll(selector + " li")).map(function (item) {
            return {title: item.textContent.trim(), poster: item.dataset.poster};
        });
    }

    // The picture, as a card of the year: a fan of the top posters on a spotlight, the year and whose it is, the
    // films and the shows numbered side by side, the hours, the genre, the place.
    function draw() {
        var films = titles(".year-summary-movies");
        var shows = titles(".year-summary-series");
        var fan = films.slice(0, 2).concat(shows.slice(0, 2));
        if (fan.length < 4) {
            fan = films.concat(shows).slice(0, 4);
        }
        return Promise.all(fan.map(function (title) { return poster(title.poster); })).then(function (images) {
            var canvas = document.createElement("canvas");
            canvas.width = 1080;
            canvas.height = 1920;
            var context = canvas.getContext("2d");
            function write(value, font, colour, x, y, width, align) {
                context.font = font;
                context.fillStyle = colour;
                context.textAlign = align || "left";
                context.fillText(fit(context, value || "", width || 940), x, y);
            }
            context.fillStyle = "#5b1fd1";
            context.fillRect(0, 0, 1080, 1920);
            context.fillStyle = "#ffc531";
            context.beginPath();
            context.arc(540, 440, 315, 0, Math.PI * 2);
            context.fill();
            var middle = (fan.length - 1) / 2;
            fan.forEach(function (title, number) {
                context.save();
                context.translate(540 + (number - middle) * 170, 460 + Math.abs(number - middle) * 26);
                context.rotate((number - middle) * 0.13);
                context.shadowColor = "rgba(20, 6, 40, 0.5)";
                context.shadowBlur = 30;
                context.shadowOffsetY = 14;
                context.fillStyle = "#ff5ca8";
                context.fillRect(-125, -188, 250, 376);
                context.shadowColor = "transparent";
                if (images[number]) {
                    context.drawImage(images[number], -125, -188, 250, 376);
                } else {
                    write(title.title.charAt(0), "800 150px " + DISPLAY, "#2a0418", 0, 50, 230, "center");
                }
                context.restore();
            });
            write(summary.dataset.heading + " " + summary.dataset.year, "800 60px " + DISPLAY, "#ffc531", 70, 830);
            write(summary.dataset.name, "800 108px " + DISPLAY, "#ffffff", 70, 935);
            [{label: summary.dataset.labelMovies, titles: films, x: 70},
             {label: summary.dataset.labelSeries, titles: shows, x: 560}].forEach(function (column) {
                if (!column.titles.length) {
                    return;
                }
                write(column.label, "600 38px " + TEXT, "#e9e0ff", column.x, 1030, 450);
                column.titles.slice(0, 5).forEach(function (title, number) {
                    var y = 1100 + number * 66;
                    write(String(number + 1), "800 48px " + DISPLAY, "#ffc531", column.x, y, 40);
                    write(title.title, "700 46px " + DISPLAY, "#ffffff", column.x + 44, y, 406);
                });
            });
            write(summary.dataset.labelHours, "600 38px " + TEXT, "#e9e0ff", 70, 1490, 450);
            write(summary.dataset.hours, "800 96px " + DISPLAY, "#ffffff", 70, 1590, 450);
            if (summary.dataset.genre) {
                write(summary.dataset.labelGenre, "600 38px " + TEXT, "#e9e0ff", 560, 1490, 450);
                write(summary.dataset.genre, "800 70px " + DISPLAY, "#ffffff", 560, 1580, 450);
            }
            // The sentence about the share is wider than the picture in most languages: smaller letters, not a cut end.
            context.font = "700 44px " + TEXT;
            var size = Math.min(44, Math.floor(44 * 940 / context.measureText(summary.dataset.rank).width));
            write(summary.dataset.rank, "700 " + size + "px " + TEXT, "#ffc531", 70, 1700);
            context.fillStyle = "rgba(255, 255, 255, 0.25)";
            context.fillRect(70, 1780, 940, 3);
            write("Jellyscope", "800 44px " + DISPLAY, "#ffffff", 70, 1850, 400);
            write(summary.dataset.year, "800 44px " + DISPLAY, "#ffc531", 1010, 1850, 400, "right");
            return canvas;
        });
    }

    // The picture of the summary, drawn once (when the summary comes, or at the first button) and shown on it.
    function prepare() {
        if (!ready) {
            ready = draw().then(function (canvas) {
                canvas.className = "year-poster-canvas";
                canvas.setAttribute("aria-hidden", "true");     // the summary's text below says the same
                summary.insertBefore(canvas, actions);
                summary.classList.add("year-has-poster");
                return new Promise(function (done) { canvas.toBlob(done, "image/png"); });
            }).then(function (blob) {
                drawn = blob;
                return blob;
            });
        }
        return ready;
    }

    function download(blob) {
        if (!blob) {
            return;
        }
        var address = URL.createObjectURL(blob);
        var link = element("a");
        link.href = address;
        link.download = fileName;
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(function () { URL.revokeObjectURL(address); }, 60000);
    }

    // Straight from the tap: a browser lets a page share only right after one, not after drawing a canvas.
    function share(blob) {
        if (!blob) {
            return;
        }
        navigator.share({files: [new File([blob], fileName, {type: "image/png"})],
                         title: summary.dataset.heading + " " + summary.dataset.year})
            .catch(function (error) {
                if (!error || error.name !== "AbortError") {
                    download(blob);             // the browser refused: the picture as a file instead
                }                               // AbortError: the person closed the share sheet
            });
    }

    if (summary) {
        actions = element("p", "year-actions");
        var saveButton = labelled("year-action year-save", ICONS.save, story.dataset.labelSave);
        saveButton.addEventListener("click", function () {
            prepare().then(download);
        });
        actions.appendChild(saveButton);
        if (navigator.canShare && window.File && navigator.canShare({files: [new File([""], fileName, {type: "image/png"})]})) {
            var shareButton = labelled("year-action year-share", ICONS.share, story.dataset.labelShare);
            shareButton.addEventListener("click", function () {
                if (drawn) {
                    share(drawn);
                } else {
                    prepare().then(share);
                }
            });
            actions.appendChild(shareButton);
        }
        summary.appendChild(actions);
    }

    showSound();
    showPause();
    show(0);
})();
