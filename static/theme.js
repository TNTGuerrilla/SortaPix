window.addEventListener("load", () => {
    // Theme toggle setup
    const toggleBtn = document.getElementById("toggle-theme");
    const htmlEl = document.documentElement;
    const body = document.body;
    
    const darkIcon = "dark_mode";
    const lightIcon = "light_mode";
    
    const updateIcon = (isDark) => {
        const iconSpan = toggleBtn?.querySelector('.material-symbols-outlined');
        if (iconSpan) {
            iconSpan.innerText = isDark ? darkIcon : lightIcon;
        }
    };

    const isDark = localStorage.getItem("theme") !== "light";
    if (isDark) {
        htmlEl.classList.add("dark");
        body.classList.add("dark");
    } else {
        htmlEl.classList.remove("dark");
        body.classList.remove("dark");
    }
    updateIcon(isDark);

    if (toggleBtn) {
        toggleBtn.onclick = () => {
            const currentlyDark = htmlEl.classList.contains("dark");
            if (currentlyDark) {
                htmlEl.classList.remove("dark");
                body.classList.remove("dark");
                localStorage.setItem("theme", "light");
                updateIcon(false);
            } else {
                htmlEl.classList.add("dark");
                body.classList.add("dark");
                localStorage.setItem("theme", "dark");
                updateIcon(true);
            }
        };
    }

    // Justified Gallery Layout Algorithm (Google Photos Style)
    // 1. Accumulate images in a row until they exceed container width.
    // 2. Calculate the Ratio to scale them down to fit exactly.
    // 3. Set explicit width/height on the container div (.thumb).
    function layoutGallery() {
        const galleries = document.querySelectorAll('.gallery');
        if (galleries.length === 0) return;

        const targetHeight = 220; // Target row height
        const gap = 4; // Spacing

        galleries.forEach(gallery => {
            const containerWidth = gallery.clientWidth - 1; // -1 for subpixel safety
            if (containerWidth <= 0) return;

            const thumbs = Array.from(gallery.querySelectorAll('.thumb'));
            let currentRow = [];
            let currentWidth = 0;

            thumbs.forEach(thumb => {
                const img = thumb.querySelector('img');
                if (!img) return;

                // If image isn't loaded, we can't layout yet. 
                // We rely on the 'load' event listener below to re-trigger layout.
                if (img.naturalWidth === 0) return;

                const aspect = img.naturalWidth / img.naturalHeight;
                const widthAtTarget = aspect * targetHeight;

                currentRow.push({ thumb, aspect, widthAtTarget });
                currentWidth += widthAtTarget;

                // Check if row is full (including gaps)
                const gapWidth = (currentRow.length - 1) * gap;
                
                if (currentWidth + gapWidth >= containerWidth) {
                    // Row is full. Scale down to fit exactly.
                    // New width = Current Width * Scale Factor
                    // New Height = Target Height * Scale Factor
                    // Scale Factor = Available Width / Content Width
                    
                    const scaleFactor = (containerWidth - gapWidth) / currentWidth;
                    const finalHeight = Math.floor(targetHeight * scaleFactor);

                    currentRow.forEach(item => {
                        const w = Math.floor(item.widthAtTarget * scaleFactor);
                        item.thumb.style.width = `${w}px`;
                        item.thumb.style.height = `${finalHeight}px`;
                        item.thumb.style.flexGrow = '0'; // Enforce rigid size
                        item.thumb.dataset.layout = "done";
                    });

                    currentRow = [];
                    currentWidth = 0;
                }
            });

            // Last row: Don't scale up. Leave at target height.
            if (currentRow.length > 0) {
                currentRow.forEach(item => {
                    item.thumb.style.width = `${Math.floor(item.widthAtTarget)}px`;
                    item.thumb.style.height = `${targetHeight}px`;
                    item.thumb.style.flexGrow = '0';
                    item.thumb.dataset.layout = "done";
                });
            }
        });
    }

    // Run layout logic
    layoutGallery();
    
    // On resize (debounced)
    let resizeTimer;
    window.addEventListener('resize', () => {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(layoutGallery, 100);
    });

    // When images load (progressive layout)
    document.body.addEventListener('load', (e) => {
        if (e.target.tagName === 'IMG' && e.target.closest('.gallery')) {
            // Re-run layout for the specific gallery this image belongs to
            // Optimization: could limit scope, but full re-layout is safer for justified grids
            layoutGallery();
        }
    }, true); // Capture phase

    // Observer for dynamic content
    const observer = new MutationObserver((mutations) => {
        layoutGallery();
    });
    observer.observe(document.body, { childList: true, subtree: true });
  
    // Map init
    const mapEl = document.getElementById("map");
    if (mapEl && typeof L !== "undefined") {
      if (!L.DomUtil.get("map")._leaflet_id) {
        const map = L.map("map").setView([20, 0], 2);
        L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
            attribution: "&copy; OpenStreetMap contributors",
        }).addTo(map);
        const markerCluster = L.markerClusterGroup();
        map.addLayer(markerCluster);
        fetch("/map_data")
            .then((res) => res.json())
            .then((locations) => {
            locations.forEach((loc) => {
                const thumb = loc.path.endsWith(".mp4")
                ? `/video_thumb?path=${encodeURIComponent(loc.path)}`
                : `/image_thumb?path=${encodeURIComponent(loc.path)}`;
                const marker = L.marker([loc.lat, loc.lng]);
                const isVideo = loc.path.match(/\.(mp4|mov|avi|mkv)$/i);
                marker.bindPopup(`
                    <div style="text-align: center;">
                        <img src="${thumb}" style="width: 150px; border-radius: 8px; margin-bottom: 8px; cursor: pointer;" 
                             onclick="openMedia('${encodeURIComponent(loc.path)}', ${!!isVideo})"
                             onerror="this.src='/static/video-placeholder.png'"><br>
                        <a href="/search_area?lat=${loc.lat}&lng=${loc.lng}&radius=5" style="color: #19CFFF; text-decoration: none; font-weight: 500;">View Nearby</a>
                    </div>
                `);
                markerCluster.addLayer(marker);
            });
            });
      }
    }
});
