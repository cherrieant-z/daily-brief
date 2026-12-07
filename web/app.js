(function () {
  var root = document.getElementById('player');
  if (!root) return;

  var audio = new Audio();
  audio.preload = 'metadata';
  audio.src = root.dataset.audio;
  audio.setAttribute('playsinline', '');

  var playBtn = document.getElementById('playBtn');
  var seek = document.getElementById('seek');
  var curEl = document.getElementById('cur');
  var durEl = document.getElementById('dur');
  var dateKey = 'brief-pos-' + root.dataset.date;
  var rateKey = 'brief-rate';
  var dragging = false;
  var total = parseFloat(root.dataset.duration) || 0;
  var lastSaved = 0;

  function fmt(sec) {
    if (!isFinite(sec) || sec < 0) sec = 0;
    var m = Math.floor(sec / 60);
    var s = Math.floor(sec % 60);
    return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
  }

  function setPlaying(on) {
    playBtn.classList.toggle('playing', on);
    playBtn.setAttribute('aria-label', on ? '暂停' : '播放');
  }

  // 失败必须让人看见：以前 play() 的 rejection 被空 catch 吞掉，
  // 音频域名不可达时用户只看到「点了没反应」，无法判断是网络还是页面坏了。
  var errEl = document.getElementById('playError');
  var errTimer = null;

  function showError(msg) {
    setPlaying(false);
    if (!errEl) return;
    errEl.textContent = msg;
    errEl.hidden = false;
    clearTimeout(errTimer);
    errTimer = setTimeout(function () { errEl.hidden = true; }, 8000);
  }

  function playOrReport() {
    var p = audio.play();
    if (p && typeof p.catch === 'function') {
      p.catch(function (err) {
        var name = (err && err.name) || '';
        if (name === 'NotAllowedError') {
          showError('浏览器拦截了自动播放，请再点一次播放键');
        } else if (name === 'AbortError') {
          // 用户连续点击或拖动进度导致的取消，不算错误
        } else {
          showError('音频加载失败，请检查网络后重试');
        }
      });
    }
  }

  audio.addEventListener('error', function () {
    var code = audio.error && audio.error.code;
    var msg = code === 4
      ? '音频地址不可用（404 或跨域被拦），请稍后重试'
      : '音频加载失败，请检查网络后重试';
    showError(msg);
  });

  playBtn.addEventListener('click', function () {
    if (audio.paused) {
      playOrReport();
    } else {
      audio.pause();
    }
  });

  audio.addEventListener('play', function () {
    setPlaying(true);
    if ('mediaSession' in navigator) navigator.mediaSession.playbackState = 'playing';
  });
  audio.addEventListener('pause', function () {
    setPlaying(false);
    if ('mediaSession' in navigator) navigator.mediaSession.playbackState = 'paused';
  });

  audio.addEventListener('loadedmetadata', function () {
    if (isFinite(audio.duration) && audio.duration > 0) {
      total = audio.duration;
      durEl.textContent = fmt(total);
    }
    var saved = parseFloat(localStorage.getItem(dateKey) || '0');
    if (saved > 3 && saved < total - 5) {
      audio.currentTime = saved;
      curEl.textContent = fmt(saved);
    }
  });

  audio.addEventListener('timeupdate', function () {
    if (!dragging && total > 0) {
      seek.value = String(Math.round((audio.currentTime / total) * 1000));
      curEl.textContent = fmt(audio.currentTime);
    }
    var now = Date.now();
    if (now - lastSaved > 2000) {
      lastSaved = now;
      try { localStorage.setItem(dateKey, String(audio.currentTime)); } catch (e) {}
    }
    if ('mediaSession' in navigator && 'setPositionState' in navigator.mediaSession) {
      try {
        navigator.mediaSession.setPositionState({
          duration: total || 0,
          playbackRate: audio.playbackRate,
          position: Math.min(audio.currentTime, total || 0)
        });
      } catch (e) {}
    }
  });

  audio.addEventListener('ended', function () {
    try { localStorage.removeItem(dateKey); } catch (e) {}
    seek.value = '1000';
  });

  seek.addEventListener('input', function () {
    dragging = true;
    var t = (parseInt(seek.value, 10) / 1000) * (total || 0);
    curEl.textContent = fmt(t);
  });
  seek.addEventListener('change', function () {
    var t = (parseInt(seek.value, 10) / 1000) * (total || 0);
    audio.currentTime = t;
    dragging = false;
  });

  document.querySelectorAll('.skip').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var delta = parseFloat(btn.dataset.skip) || 0;
      audio.currentTime = Math.max(0, Math.min((total || audio.duration || 0), audio.currentTime + delta));
    });
  });

  var speeds = document.querySelectorAll('.speed');
  function applyRate(rate) {
    audio.playbackRate = rate;
    speeds.forEach(function (b) {
      b.classList.toggle('on', parseFloat(b.dataset.rate) === rate);
    });
    try { localStorage.setItem(rateKey, String(rate)); } catch (e) {}
  }
  speeds.forEach(function (btn) {
    btn.addEventListener('click', function () {
      applyRate(parseFloat(btn.dataset.rate));
    });
  });
  var savedRate = parseFloat(localStorage.getItem(rateKey) || '1');
  if (savedRate && savedRate !== 1) applyRate(savedRate);

  var select = document.getElementById('dateSelect');
  if (select) {
    select.addEventListener('change', function () { location.href = select.value; });
  }

  if ('mediaSession' in navigator) {
    var icon = document.querySelector('link[rel="apple-touch-icon"]');
    navigator.mediaSession.metadata = new MediaMetadata({
      title: root.dataset.title,
      artist: '每日早间情报简报',
      album: root.dataset.date,
      artwork: icon ? [
        { src: icon.href, sizes: '192x192', type: 'image/png' },
        { src: icon.href.replace('192', '512'), sizes: '512x512', type: 'image/png' }
      ] : []
    });
    var handlers = {
      play: function () { playOrReport(); },
      pause: function () { audio.pause(); },
      seekbackward: function (d) {
        audio.currentTime = Math.max(0, audio.currentTime - (d.seekOffset || 15));
      },
      seekforward: function (d) {
        audio.currentTime = Math.min(total || audio.duration || 0, audio.currentTime + (d.seekOffset || 15));
      },
      seekto: function (d) {
        if (typeof d.seekTime === 'number') audio.currentTime = d.seekTime;
      }
    };
    Object.keys(handlers).forEach(function (action) {
      try { navigator.mediaSession.setActionHandler(action, handlers[action]); } catch (e) {}
    });
  }
})();
