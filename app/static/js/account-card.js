// Account card interactions (loaded once, not per-card)

// Dropdown toggle
function toggleDropdown(btn) {
  const menu = btn.nextElementSibling;
  document.querySelectorAll('.dropdown-menu').forEach(m => {
    if (m !== menu) m.classList.add('hidden');
  });
  menu.classList.toggle('hidden');
}

document.addEventListener('click', function(e) {
  if (!e.target.closest('.dropdown')) {
    document.querySelectorAll('.dropdown-menu').forEach(m => m.classList.add('hidden'));
  }
});

// Delete confirmation modal
let pendingDelete = { button: null, accountId: null, accountName: '' };

function confirmDelete(accountName, accountId) {
  const btn = event.target.closest('button');
  pendingDelete = { button: btn, accountId, accountName };

  let modal = document.getElementById('delete-confirm-modal');
  if (!modal) {
    modal = document.createElement('div');
    modal.id = 'delete-confirm-modal';
    modal.className = 'fixed inset-0 bg-black/50 z-50 flex items-center justify-center hidden';
    modal.innerHTML = `
      <div class="bg-white rounded-xl shadow-xl max-w-md w-full mx-4">
        <div class="p-4 border-b border-slate-200 flex justify-between items-center">
          <h3 class="text-lg font-semibold text-slate-800">Konfirmasi Hapus</h3>
          <button onclick="closeDeleteModal()" class="p-1 rounded hover:bg-slate-100 text-slate-500">
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"></path>
            </svg>
          </button>
        </div>
        <div class="p-4">
          <p class="text-slate-600">Yakin ingin menghapus akun <strong id="delete-account-name" class="text-red-600"></strong>? Tindakan ini tidak bisa dibatalkan.</p>
        </div>
        <div class="p-4 border-t border-slate-200 flex justify-end gap-2">
          <button onclick="closeDeleteModal()" class="px-4 py-2 text-slate-600 hover:text-slate-800">Batal</button>
          <button onclick="executeDelete()" class="bg-red-600 text-white px-4 py-2 rounded-lg hover:bg-red-700 flex items-center gap-2">
            <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"></path></svg>
            Hapus
          </button>
        </div>
      </div>
    `;
    document.body.appendChild(modal);
  }

  document.getElementById('delete-account-name').textContent = accountName;
  modal.classList.remove('hidden');
  return false;
}

function closeDeleteModal() {
  const modal = document.getElementById('delete-confirm-modal');
  if (modal) modal.classList.add('hidden');
  pendingDelete = { button: null, accountId: null, accountName: '' };
}

function executeDelete() {
  const modal = document.getElementById('delete-confirm-modal');
  modal.classList.add('hidden');

  if (!pendingDelete.button) return;

  fetch(`/api/accounts/${pendingDelete.accountId}`, { method: 'DELETE' })
    .then(response => {
      if (response.status === 404) {
        showToast('Akun sudah tidak ditemukan (mungkin sudah dihapus)', 'error');
        window.location.reload();
      } else if (!response.ok) {
        return response.json().then(err => {
          throw new Error(err.detail || 'Gagal menghapus');
        });
      } else {
        showToast('Akun berhasil dihapus', 'success');
        const card = pendingDelete.button.closest('.account-card');
        if (card) card.remove();
      }
    })
    .catch(err => {
      showToast('Gagal menghapus: ' + err.message, 'error');
    });

  pendingDelete = { button: null, accountId: null, accountName: '' };
}
