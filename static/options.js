// static/options.js

// options button
function toggleDropdown(button) {
    const thumb = button.closest(".thumb") || button.closest(".album-card");
    const dropdown = button.nextElementSibling;
    
    // Close all other dropdowns and remove `.open` class from other elements
    document.querySelectorAll(".dropdown").forEach(d => d.classList.add("hidden"));
    document.querySelectorAll(".thumb, .album-card").forEach(t => t.classList.remove("open"));
    
    // Toggle this one
    const wasHidden = dropdown.classList.contains("hidden");
    if (wasHidden) {
        dropdown.classList.remove("hidden");
        if (thumb) thumb.classList.add("open");
    }
}

// add file to album
async function addToAlbum(filename) {
    filename = decodeURIComponent(filename);
    const album = await customPrompt("Enter album name to add this media to:");
    if (!album) return;
    
    fetch(`/add_to_album`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename, album })
    })
    .then(res => res.json())
    .then(data => {
        if (data.error) {
            customAlert(data.error, "Error");
        }
        // no success popup
    });
}

// set file as album cover
async function setAsAlbumCover(filename) {
    filename = decodeURIComponent(filename);
    let album = await customPrompt("Enter album name to set this as cover for:");
    if (!album) return;
    
    // Use the cropper
    if (typeof openCropModal === 'function') {
        openCropModal(filename, 'album', album);
    } else {
        customAlert("Cropper not available.", "Error");
    }
}

// set file as profile picture
async function setAsProfilePicture(filename) {
    filename = decodeURIComponent(filename);
    let person = null;
    
    // Try to guess person from URL
    const match = window.location.pathname.match(/\/people\/(.+)/);
    if (match) {
        person = decodeURIComponent(match[1]);
    } else {
        person = await customPrompt("Enter person name to set this as profile picture for:");
    }
    
    if (!person) return;

    // Use the cropper
    if (typeof openCropModal === 'function') {
        openCropModal(filename, 'person', person);
    } else {
        customAlert("Cropper not available.", "Error");
    }
}

// open file location
function openDirectory(filename) {
    filename = decodeURIComponent(filename);
    fetch(`/open_directory?path=${encodeURIComponent(filename)}`, { method: "POST" })
    .then(res => res.json())
    .then(data => {
        if (data.error) {
            customAlert(data.error, "Error");
        }
        // no success popup
      });
    }
    
  // Photos and videos that look like this one.
  function handleViewSimilar(filename) {
    window.location.href = `/similar?path=${encodeURIComponent(decodeURIComponent(filename))}`;
  }
  
  
  // delete file
  async function deleteFile(filename) {
      filename = decodeURIComponent(filename);
      if (!(await customConfirm(`Are you sure you want to delete "${filename}"?`))) return;
      fetch(`/delete/${encodeURIComponent(filename)}`, { method: "DELETE" })
      .then(res => res.json())
      .then(async data => {
          await customAlert(data.message || "File deleted");
          location.reload();
        });
    }
    
    // rename file
    async function renameFile(filename) {
        filename = decodeURIComponent(filename);
        const newName = await customPrompt("Enter new filename (with extension):", filename);
        if (!newName || newName === filename) return;
        fetch(`/rename_file`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ old_name: filename, new_name: newName })
        }).then(res => res.json()).then(async data => {
            if (data.error) return customAlert(data.error, "Error");
            await customAlert(data.message || "File renamed");
            location.reload();
        });
    }
    

// The inside of a gallery tile: thumbnail, options button, and dropdown.
// Built with DOM calls and closures, so a file name holding quotes or
// markup is only ever data (never parsed as HTML or JavaScript).
function fillThumb(thumb, normalizedPath, isVideo) {
    const encodedPath = encodeURIComponent(normalizedPath);
    const img = document.createElement("img");
    img.loading = "lazy";
    if (isVideo) {
        img.alt = "video";
        img.src = `/video_thumb?path=${encodedPath}`;
        img.onerror = () => { img.onerror = null; img.src = "/static/video-placeholder.png"; };
    } else {
        img.alt = "media";
        img.src = `/image_thumb?path=${encodedPath}`;
    }
    thumb.appendChild(img);
    if (isVideo) {
        const badge = document.createElement("div");
        badge.className = "video-badge";
        badge.appendChild(materialIcon("play_circle", "16px"));
        thumb.appendChild(badge);
    }
    const overlay = document.createElement("div");
    overlay.className = "thumb-overlay";
    thumb.appendChild(overlay);

    const optionsBtn = document.createElement("button");
    optionsBtn.className = "options-btn-mini";
    optionsBtn.appendChild(materialIcon("more_vert", "18px"));
    optionsBtn.onclick = (event) => { event.stopPropagation(); toggleDropdown(optionsBtn); };
    thumb.appendChild(optionsBtn);

    const dropdown = document.createElement("div");
    dropdown.className = "dropdown hidden";
    dropdown.onclick = (event) => event.stopPropagation();
    const actions = [
        ["Add to Album", addToAlbum],
        ["Open Folder", openDirectory],
        ["View Similar", handleViewSimilar],
        ["Delete", deleteFile],
        ["Rename", renameFile],
    ];
    for (const [label, action] of actions) {
        const item = document.createElement("button");
        item.textContent = label;
        item.onclick = () => action(encodedPath);
        dropdown.appendChild(item);
    }
    thumb.appendChild(dropdown);
}

function materialIcon(name, size) {
    const icon = document.createElement("span");
    icon.className = "material-symbols-outlined";
    icon.style.fontSize = size;
    icon.textContent = name;
    return icon;
}

    const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/updates`);
    socket.onmessage = (event) => {
        const data = JSON.parse(event.data);
        if (data.type === "new_media") {
            const galleryContainer = document.querySelector(".gallery-container");
            if (!galleryContainer) return;

            // Find the first date group to prepend to
            let firstGroup = galleryContainer.querySelector(".date-group");
            let gallery;

            if (!firstGroup) {
                // Create new group if none exist
                const groupDiv = document.createElement('div');
                groupDiv.className = 'date-group';
                groupDiv.innerHTML = `<div class="date-label">New</div><div class="gallery"></div>`;
                galleryContainer.prepend(groupDiv);
                gallery = groupDiv.querySelector('.gallery');
            } else {
                gallery = firstGroup.querySelector('.gallery');
            }
            
            const normalizedPath = data.path.replace(/\\/g, '/'); // Ensure forward slashes for JS
            const isVideo = /\.(mp4|mov|avi|mkv)$/i.test(normalizedPath);

            const thumb = document.createElement("div");
            thumb.className = "thumb";
            thumb.dataset.path = normalizedPath;
            thumb.dataset.stack = "[]";
            // normalizedPath is already decoded, as showModal expects.
            thumb.onclick = () => showModal(normalizedPath, isVideo);
            fillThumb(thumb, normalizedPath, isVideo);
            gallery.prepend(thumb); // Add new item to top
    }
};

async function renamePerson(name) {
    const newName = await customPrompt(`Rename ${name} to:`);
    if (!newName || newName === name) return;
    // Not a form submit, which would show a refusal as a page of raw JSON.
    const res = await fetch("/rename_person", {
        method: "POST",
        body: new URLSearchParams({ original: name, new_name: newName })
    });
    if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        return customAlert(data.error || "The person could not be renamed.", "Error");
    }
    window.location.href = `/people/${encodeURIComponent(newName.trim())}`;
}

async function hidePerson(name) {
    if (!(await customConfirm(`Hide ${name} from the people view?`))) return;
    fetch("/blacklist_person", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name })
    }).then(res => res.json()).then(async data => {
        await customAlert(data.message || "Person hidden.");
        location.reload();
    });
}

async function removePerson(name) {
    const sure = await customConfirm(
        `Use this when "${name}" is not a person, such as a tire mistaken for a face. The group and all of its `
        + "boxes are removed. Your photos, and other people in them, stay. If the group also "
        + "holds a real face, that face is removed too, so remove the wrong ones from their photos one at a time "
        + "instead. This cannot be undone.", "Not a Face");
    if (!sure) return;
    try {
        const res = await fetch("/not_a_person", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name })
        });
        const data = await res.json();
        if (data.error) return customAlert(data.error, "Error");
        await customAlert(data.message);
        window.location.href = "/people";
    } catch (e) {
        console.error(e);
        customAlert("Failed to remove this group.", "Error");
    }
}

function showPersonDetails(name) {
    fetch(`/person_details/${encodeURIComponent(name)}`)
      .then(res => res.json())
      .then(data => {
        if (data.error) return customAlert(data.error, "Error");
  
        const container = document.getElementById("person-content");
        container.innerHTML = ""; // Clear previous content

        container.style.flexDirection = "column";
        container.style.alignItems = "flex-center";
  
        // Title
        const title = document.createElement("h2");
        title.textContent = name;
        title.style.marginBottom = "1rem";
        title.style.fontSize = "1.1rem";
        container.appendChild(title);
  
        // Section container
        const section = document.createElement("div");
        section.className = "meta-section";
  
        const formatBytes = bytes =>
          bytes > 0 ? `${(bytes / 1024 / 1024).toFixed(2)} MB` : "N/A";
  
        const info = [
          { label: "Total Media", value: data.total },
          { label: "Images", value: data.images },
          { label: "Videos", value: data.videos },
          { label: "Size Range", value: `${formatBytes(data.min_size)} – ${formatBytes(data.max_size)}` },
          { label: "First Seen", value: data.first_seen ? new Date(data.first_seen * 1000).toLocaleString() : "N/A" },
          { label: "Last Seen", value: data.last_seen ? new Date(data.last_seen * 1000).toLocaleString() : "N/A" },
          { label: "Common Objects", value: data.objects, isList: true }
        ];
  
        info.forEach(item => {
          const row = document.createElement("div");
          row.className = "meta-item";
  
          const label = document.createElement("span");
          label.textContent = item.label;
  
          const val = document.createElement("span");

          if (item.isList && Array.isArray(item.value) && item.value.length > 0) {
            const list = document.createElement("ul");
            list.style.margin = 0;
            list.style.paddingLeft = "1.2rem";
            list.style.textAlign = "left";
    
            item.value.forEach(obj => {
                const li = document.createElement("li");
                li.textContent = obj;
                list.appendChild(li);
            });
    
            val.style.display = "block";
            val.appendChild(list);
          } else {
            val.textContent = Array.isArray(item.value) ? (item.value.join(", ") || "None") : item.value;
          }
  
          row.appendChild(label);
          row.appendChild(val);
          section.appendChild(row);
        });
  
        const sectionWrapper = document.createElement("div");
        sectionWrapper.className = "meta-section";
        sectionWrapper.appendChild(section);

        container.appendChild(title);
        container.appendChild(sectionWrapper);
  
        // Show modal
        document.getElementById("person-modal").style.display = "flex";
      });
}

function closePersonModal() {
document.getElementById("person-modal").style.display = "none";
}

function exportPerson(name) {
    window.location.href = `/export_person/${encodeURIComponent(name)}`;
}

function createAlbum(name) {
    fetch("/create_album_from_person", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name })
    }).then(res => res.json()).then(data =>
        data.error ? customAlert(data.error, "Error") : customAlert(data.message || "Album created."));
}

async function mergePerson(current) {
    const mergeWith = await customPrompt(`Merge ${current} with who?`);
    if (!mergeWith || mergeWith === current) return;
    
    const rename = await customPrompt("Optional: rename merged identity (leave blank to keep current)", current);
    
    fetch("/merge_people", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
            source: mergeWith,
            target: current,
            rename: rename || current
        })
    }).then(res => res.json()).then(async data => {
      if (data.error) return customAlert(data.error, "Error");
      await customAlert((data.message || "Merged successfully.") + (data.warning ? " " + data.warning : ""));
      location.reload();
    });
}

async function renameAlbum(id, currentName) {
    const newName = await customPrompt(`Rename album "${currentName}" to:`, currentName);
    if (!newName || newName === currentName) return;
    fetch("/rename_album", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id, new_name: newName })
    }).then(res => res.json()).then(async data => {
      await customAlert(data.message || "Renamed");
      location.reload();
    });
}

async function deleteAlbum(id, name) {
    if (!(await customConfirm(`Are you sure you want to delete album "${name}"?`))) return;
    fetch(`/delete_album/${id}`, { method: "DELETE" })
    .then(res => res.json())
    .then(async data => {
        await customAlert(data.message || "Deleted");
        location.reload();
    });
}

async function mergeAlbum(targetName) {
    const mergeName = await customPrompt(`Merge album "${targetName}" with:`);
    if (!mergeName || mergeName === targetName) return;
    fetch("/merge_albums", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source: mergeName, target: targetName })
    }).then(res => res.json()).then(async data => {
        await customAlert(data.message || "Merged");
        location.reload();
    });
}

async function combineAlbums(name1) {
    const name2 = await customPrompt(`Combine "${name1}" with:`);
    if (!name2) return;
    const combined = await customPrompt("Name of the new combined album:");
    if (!combined) return;
    fetch("/combine_albums", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ album1: name1, album2: name2, new_name: combined })
    }).then(res => res.json()).then(async data => {
        await customAlert(data.message || "Combined");
        location.reload();
    });
}

// Global click listener
document.addEventListener("click", e => {
    const clickedDropdown = e.target.closest(".dropdown");
    const clickedButton = e.target.closest(".options-btn, .options-btn-mini, .icon-btn");
  
    if (!clickedDropdown && !clickedButton) {
      document.querySelectorAll(".dropdown").forEach(d => d.classList.add("hidden"));
      document.querySelectorAll(".thumb, .album-card").forEach(t => t.classList.remove("open"));
    }
  });