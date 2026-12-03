// Show or hide the given password fields. Defaults to the field with id "password".
function togglePassword(...ids) {
    if (ids.length === 0) ids = ['password'];
    ids.forEach(id => {
        const field = document.getElementById(id);
        if (field) field.type = field.type === 'password' ? 'text' : 'password';
    });
}


// The song request form:
//  - "Add another song" copies the last row with its boxes emptied, and × removes a row
//  - when Spotify is set up, typing a title shows Spotify's matches to pick from
document.querySelectorAll('.song-form').forEach(form => {
    const rows = form.querySelector('.song-rows');
    const addButton = form.querySelector('.add-song');
    const searchURL = form.dataset.search;  // only there when Spotify is set up
    if (!rows || !addButton) return;

    const updateRemoveButtons = () => {
        const all = rows.querySelectorAll('.song-row');
        all.forEach(row => { row.querySelector('.remove-row').hidden = all.length === 1; });
    };

    rows.addEventListener('click', event => {
        const button = event.target.closest('.remove-row');
        if (!button) return;
        button.closest('.song-row').remove();
        updateRemoveButtons();
    });

    addButton.addEventListener('click', () => {
        const row = rows.querySelector('.song-row:last-child').cloneNode(true);
        row.querySelectorAll('input').forEach(input => { input.value = ''; });
        hideSuggestions(row);
        rows.append(row);
        updateRemoveButtons();
        row.querySelector('input[name="title"]').focus();
    });

    updateRemoveButtons();

    // ---- Spotify suggestions

    const timers = new WeakMap();
    let latestSearch = 0;

    function hideSuggestions(row) {
        const list = row.querySelector('.suggestions');
        list.hidden = true;
        list.replaceChildren();
    }

    function pick(row, song) {
        row.querySelector('input[name="title"]').value = song.title;
        row.querySelector('input[name="artist"]').value = song.artist;
        row.querySelector('input[name="uri"]').value = song.uri;
        hideSuggestions(row);
    }

    function showSuggestions(row, results) {
        const list = row.querySelector('.suggestions');
        list.replaceChildren();
        results.forEach(song => {
            const item = document.createElement('li');
            item.setAttribute('role', 'option');
            if (song.image) {
                const art = document.createElement('img');
                art.src = song.image;
                art.alt = '';
                item.append(art);
            }
            const text = document.createElement('span');
            const title = document.createElement('strong');
            title.textContent = song.title;
            const artist = document.createElement('small');
            artist.textContent = song.artist;
            text.append(title, artist);
            item.append(text);
            // mousedown rather than click, so it happens before the box loses focus
            item.addEventListener('mousedown', event => {
                event.preventDefault();
                pick(row, song);
            });
            item.song = song;
            list.append(item);
        });
        list.hidden = results.length === 0;
    }

    async function search(row, query) {
        const thisSearch = ++latestSearch;
        try {
            const response = await fetch(`${searchURL}?q=${encodeURIComponent(query)}`);
            if (!response.ok) return;
            const { results } = await response.json();
            // Ignore answers that arrive after the guest has typed more
            if (thisSearch === latestSearch) showSuggestions(row, results);
        } catch {
            // No suggestions this time. They can still type the song in.
        }
    }

    form.addEventListener('input', event => {
        const row = event.target.closest('.song-row');
        if (!row) return;
        // Typing over a picked song means it's no longer the exact Spotify track
        if (['title', 'artist'].includes(event.target.name)) {
            row.querySelector('input[name="uri"]').value = '';
        }
        if (!searchURL || event.target.name !== 'title') return;

        clearTimeout(timers.get(row));
        const query = event.target.value.trim();
        if (query.length < 2) {
            hideSuggestions(row);
            return;
        }
        // Wait until they pause typing, rather than searching on every letter
        timers.set(row, setTimeout(() => search(row, query), 250));
    });

    // Arrow keys move through the suggestions, Enter picks one, Escape closes them
    form.addEventListener('keydown', event => {
        if (event.target.name !== 'title') return;
        const row = event.target.closest('.song-row');
        const items = [...row.querySelectorAll('.suggestions li')];
        if (items.length === 0 || row.querySelector('.suggestions').hidden) return;

        const current = items.findIndex(item => item.classList.contains('active'));
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault();
            const step = event.key === 'ArrowDown' ? 1 : -1;
            const next = (current + step + items.length) % items.length;
            items.forEach((item, i) => item.classList.toggle('active', i === next));
        } else if (event.key === 'Enter' && current >= 0) {
            event.preventDefault();  // pick the song instead of sending the form
            pick(row, items[current].song);
        } else if (event.key === 'Escape') {
            hideSuggestions(row);
        }
    });

    form.addEventListener('focusout', event => {
        if (event.target.name === 'title') hideSuggestions(event.target.closest('.song-row'));
    });
});


// Copy buttons on the host page (the guest link and the song list)
document.querySelectorAll('.copy-text').forEach(button => {
    button.addEventListener('click', async () => {
        const box = document.getElementById(button.dataset.target);
        if (!box) return;
        box.closest('details')?.setAttribute('open', '');
        box.select();
        try {
            await navigator.clipboard.writeText(box.value);
        } catch {
            document.execCommand('copy');  // Older browsers
        }
        const label = button.textContent;
        button.textContent = 'Copied ✓';
        setTimeout(() => { button.textContent = label; }, 2000);
    });
});
