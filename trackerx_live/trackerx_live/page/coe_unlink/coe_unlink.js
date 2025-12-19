frappe.pages['coe-unlink'].on_page_load = function(wrapper) {
    var page = frappe.ui.make_app_page({
        parent: wrapper,
        title: 'COE Unlink',
        single_column: true
    });

    // Initialize page content
    new COEUnlinkPage(page);
};

class COEUnlinkPage {
    constructor(page) {
        this.page = page;
        this.current_tag = null;

        // RFID Scanner properties
        this.rfidScannerActive = false;
        this.scannedRfidData = '';
        this.isScanning = false;

        this.setup_page();
    }

    setup_page() {
        this.create_layout();
        this.bind_events();
        this.setup_shortcuts();
        this.load_recent_history();

        // Auto-activate RFID scanner
        setTimeout(() => {
            this.activateRFIDScanner();
        }, 1000);
    }

    create_layout() {
        const html = `
            <div class="coe-unlink-container">
                <!-- Header Section -->
                <div class="page-header">
                    <h2><i class="fa fa-unlink"></i> COE Production Item Unlink</h2>
                    <p>Scan or enter RFID tag number to unlink production items</p>
                </div>

                <!-- RFID Input Section -->
                <div class="input-section card">
                    <div class="card-body">
                        <div class="form-group">
                            <label for="rfid-input" class="form-label">
                                <i class="fa fa-tags"></i> RFID Tag Number
                            </label>
                            <!-- RFID Input Field -->
                            <div class="input-group input-group-lg mb-3">
                                <span class="input-group-text">
                                    <i class="fa fa-barcode"></i>
                                </span>
                                <input type="text"
                                       id="rfid-input"
                                       class="form-control"
                                       placeholder="Scan RFID tag or type manually..."
                                       autocomplete="off">
                            </div>

                            <!-- Scanner Status -->
                            <div id="scanner-status" class="mb-3 text-center">
                                <small class="text-muted">RFID Scanner: Inactive</small>
                            </div>

                            <!-- Action Buttons -->
                            <div class="d-flex gap-3 justify-content-center mb-3">
                                <button class="btn btn-success btn-lg" id="activate-scanner-btn">
                                    <i class="fa fa-radio-handheld"></i> Activate Scanner
                                </button>
                                <button class="btn btn-primary btn-lg" id="check-tag-btn">
                                    <i class="fa fa-search"></i> Check Tag
                                </button>
                            </div>

                            <!-- Help Text -->
                            <small class="form-text text-muted text-center d-block">
                                <i class="fa fa-info-circle"></i>
                                Activate scanner and scan RFID tag, or manually enter the tag number
                            </small>
                        </div>
                    </div>
                </div>

                <!-- Status Display -->
                <div id="status-display" class="status-section"></div>

                <!-- Production Item Info -->
                <div id="item-info" class="item-info-section" style="display: none;">
                    <div class="card">
                        <div class="card-header bg-info text-white">
                            <h5><i class="fa fa-info-circle"></i> Production Item Information</h5>
                        </div>
                        <div class="card-body">
                            <div id="item-details"></div>
                            <div class="action-buttons mt-4 text-center">
                                <button class="btn btn-danger btn-lg me-3" id="unlink-btn">
                                    <i class="fa fa-unlink"></i> Unlink Production Item
                                </button>
                                <button class="btn btn-secondary btn-lg" id="cancel-btn">
                                    <i class="fa fa-times"></i> Cancel
                                </button>
                            </div>
                        </div>
                    </div>
                </div>

                <!-- History Section -->
                <div class="history-section card mt-4">
                    <div class="card-header">
                        <h5><i class="fa fa-history"></i> Recent Unlink Operations</h5>
                        <button class="btn btn-sm btn-outline-primary" id="refresh-history-btn">
                            <i class="fa fa-refresh"></i> Refresh
                        </button>
                    </div>
                    <div class="card-body">
                        <div id="unlink-history">
                            <div class="text-center text-muted">
                                <i class="fa fa-spinner fa-spin"></i> Loading history...
                            </div>
                        </div>
                    </div>
                </div>
            </div>

            <style>
                .coe-unlink-container {
                    max-width: 1200px;
                    margin: 0 auto;
                    padding: 20px;
                }

                .page-header {
                    text-align: center;
                    margin-bottom: 30px;
                    padding: 20px;
                    background: linear-gradient(135deg, #96BE38 0%, #96BE36 100%);
                    color: white;
                    border-radius: 10px;
                }

                .page-header h2 {
                    margin-bottom: 10px;
                    font-weight: 300;
                }

                .input-section {
                    margin-bottom: 20px;
                    box-shadow: 0 4px 6px rgba(0, 0, 0, 0.1);
                }

                .input-group-lg .form-control {
                    font-size: 1.2rem;
                    padding: 15px;
                }

                /* Button styling */
                .d-flex.gap-3 {
                    gap: 1rem !important;
                }

                .btn-lg {
                    padding: 12px 24px;
                    font-size: 1rem;
                    min-width: 160px;
                }

                #scanner-status {
                    background: #f8f9fa;
                    padding: 8px 16px;
                    border-radius: 6px;
                    border: 1px solid #e9ecef;
                }

                #scanner-status .text-success {
                    font-weight: 600;
                    color: #28a745 !important;
                }

                #scanner-status .text-muted {
                    color: #6c757d !important;
                }

                .item-info-section .card {
                    box-shadow: 0 4px 8px rgba(0, 0, 0, 0.1);
                    border-left: 5px solid #17a2b8;
                }

                .action-buttons .btn {
                    margin: 0 10px;
                    min-width: 180px;
                }

                .history-section {
                    box-shadow: 0 2px 4px rgba(0, 0, 0, 0.1);
                }

                .history-section .card-header {
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                }

                .history-item {
                    padding: 15px;
                    border-bottom: 1px solid #eee;
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                }

                .history-item:last-child {
                    border-bottom: none;
                }

                .status-section {
                    margin: 20px 0;
                }

                .alert {
                    border-radius: 8px;
                    font-size: 1.1rem;
                }

                /* Focus states */
                #rfid-input:focus {
                    border-color: #667eea;
                    box-shadow: 0 0 0 0.2rem rgba(102, 126, 234, 0.25);
                }

                /* Animation */
                .card {
                    transition: transform 0.2s ease-in-out;
                }

                .card:hover {
                    transform: translateY(-2px);
                }

                /* Responsive Design */
                @media (max-width: 768px) {
                    .coe-unlink-container {
                        padding: 10px;
                    }

                    .d-flex.gap-3 {
                        flex-direction: column;
                        gap: 0.5rem !important;
                    }

                    .btn-lg {
                        width: 100%;
                        margin-bottom: 10px;
                        min-width: unset;
                    }

                    .action-buttons .btn {
                        display: block;
                        width: 100%;
                        margin: 5px 0;
                    }

                    .history-item {
                        flex-direction: column;
                        align-items: flex-start;
                    }

                    .input-group-lg .form-control {
                        font-size: 1rem;
                        padding: 12px;
                    }
                }
            </style>
        `;

        this.page.main.html(html);
    }

    bind_events() {
        const self = this;

        // RFID input events
        $('#rfid-input').on('keypress', function(e) {
            if (e.which === 13) { // Enter key
                e.preventDefault();
                self.check_tag();
            }
        });

        $('#check-tag-btn').on('click', function() {
            self.check_tag();
        });

        // Action buttons
        $('#unlink-btn').on('click', function() {
            self.unlink_production_item();
        });

        $('#cancel-btn').on('click', function() {
            self.reset_form();
        });

        // History refresh
        $('#refresh-history-btn').on('click', function() {
            self.load_recent_history();
        });

        // Scanner control
        $('#activate-scanner-btn').on('click', function() {
            if (self.rfidScannerActive) {
                self.deactivateRFIDScanner();
            } else {
                self.activateRFIDScanner();
            }
        });

        // Auto-focus on RFID input
        setTimeout(() => {
            $('#rfid-input').focus();
        }, 500);
    }

    setup_shortcuts() {
        const self = this;

        // Keyboard shortcuts
        $(document).on('keydown', function(e) {
            // F5 to focus RFID input
            if (e.which === 116) { // F5
                e.preventDefault();
                $('#rfid-input').focus().select();
            }
            // Escape to reset
            if (e.which === 27) { // ESC
                self.reset_form();
            }
        });
    }

    check_tag() {
        const tag_number = $('#rfid-input').val().trim();

        if (!tag_number) {
            this.show_error('Please enter a tag number');
            return;
        }

        this.show_loading('Checking tag status...');

        frappe.call({
            method: 'trackerx_live.trackerx_live.api.coe_unlink.get_production_item_info',
            args: { tag_number: tag_number },
            callback: (response) => {
                if (response.message?.success) {
                    this.show_production_item_info(response.message);
                } else {
                    this.show_error(response.message?.error || 'Failed to check tag');
                }
            },
            error: (error) => {
                this.show_error('System error occurred');
                console.error(error);
            }
        });
    }

    show_production_item_info(data) {
        const item = data.production_item;

        $('#status-display').html(`
            <div class="alert alert-success">
                <i class="fa fa-check-circle"></i> Tag found and active!
            </div>
        `);

        const details_html = `
            <div class="row">
                <div class="col-md-6">
                    <table class="table table-borderless">
                        <tr><td><strong>Item Number:</strong></td><td>${item.production_item_number || '-'}</td></tr>
                        <tr><td><strong>Tracking Order:</strong></td><td>${item.tracking_order || '-'}</td></tr>
                        <tr><td><strong>Component:</strong></td><td>${item.component || '-'}</td></tr>
                        <tr><td><strong>Size:</strong></td><td>${item.size || '-'}</td></tr>
                        <tr><td><strong>Quantity:</strong></td><td>${item.quantity || '-'}</td></tr>
                    </table>
                </div>
                <div class="col-md-6">
                    <table class="table table-borderless">
                        <tr><td><strong>Current Status:</strong></td><td><span class="badge badge-info">${item.status || '-'}</span></td></tr>
                        <tr><td><strong>Current Operation:</strong></td><td>${item.current_operation || '-'}</td></tr>
                        <tr><td><strong>Next Operation:</strong></td><td>${item.next_operation || '-'}</td></tr>
                        <tr><td><strong>Workstation:</strong></td><td>${item.current_workstation || '-'}</td></tr>
                        <tr><td><strong>Device ID:</strong></td><td>${item.device_id || '-'}</td></tr>
                    </table>
                </div>
            </div>
        `;

        $('#item-details').html(details_html);
        $('#item-info').slideDown();

        this.current_tag = data.tag_number;
    }

    unlink_production_item() {
        if (!this.current_tag) {
            this.show_error('No tag selected');
            return;
        }

        frappe.confirm(
            'Are you sure you want to unlink this production item? This action cannot be undone.',
            () => {
                this.show_loading('Unlinking production item...');

                frappe.call({
                    method: 'trackerx_live.trackerx_live.api.coe_unlink.coe_unlink_production_item',
                    args: { tag_number: this.current_tag },
                    callback: (response) => {
                        if (response.message?.success) {
                            this.show_success_result(response.message);
                            this.add_to_history(response.message);
                        } else {
                            this.show_error(response.message?.error || 'Unlink operation failed');
                        }
                    },
                    error: (error) => {
                        this.show_error('System error during unlink operation');
                        console.error(error);
                    }
                });
            }
        );
    }

    show_success_result(data) {
        $('#status-display').html(`
            <div class="alert alert-success">
                <h5><i class="fa fa-check-circle"></i> Unlink Successful!</h5>
                <p><strong>Production Item:</strong> ${data.production_item.number || data.production_item.id}</p>
                <p><strong>Component:</strong> ${data.production_item.component || '-'}</p>
                <p><strong>Time:</strong> ${frappe.datetime.str_to_user(data.timestamp)}</p>
            </div>
        `);

        $('#item-info').slideUp();

        // Auto-reset after 3 seconds
        setTimeout(() => {
            this.reset_form();
        }, 3000);
    }

    show_loading(message) {
        $('#status-display').html(`
            <div class="alert alert-info">
                <i class="fa fa-spinner fa-spin"></i> ${message}
            </div>
        `);
    }

    show_error(message) {
        $('#status-display').html(`
            <div class="alert alert-danger">
                <i class="fa fa-exclamation-triangle"></i> ${message}
            </div>
        `);
    }

    reset_form() {
        $('#rfid-input').val('').focus();
        $('#item-info').hide();
        $('#status-display').empty();
        this.current_tag = null;

        // Reactivate scanner for next scan
        setTimeout(() => {
            this.activateRFIDScanner();
        }, 500);
    }

    add_to_history(data) {
        // Add to local history display at the top
        const history_item = `
            <div class="history-item">
                <div>
                    <span class="badge badge-success">UNLINKED</span>
                    <strong>${data.production_item.number || data.production_item.id}</strong>
                    ${data.production_item.component ? ' - ' + data.production_item.component : ''}
                    ${data.production_item.size ? ' (Size: ' + data.production_item.size + ')' : ''}
                </div>
                <small class="text-muted">${frappe.datetime.str_to_user(data.timestamp)}</small>
            </div>
        `;

        $('#unlink-history').prepend(history_item);

        // Remove loading state if present
        $('#unlink-history .text-center').remove();
    }

    load_recent_history() {
        $('#unlink-history').html(`
            <div class="text-center text-muted">
                <i class="fa fa-spinner fa-spin"></i> Loading history...
            </div>
        `);

        frappe.call({
            method: 'trackerx_live.trackerx_live.api.coe_unlink.get_recent_unlink_history',
            args: { limit: 10 },
            callback: (response) => {
                if (response.message?.success) {
                    this.render_history(response.message.history);
                } else {
                    $('#unlink-history').html(`
                        <div class="text-center text-muted">
                            <i class="fa fa-exclamation-triangle"></i> Failed to load history
                        </div>
                    `);
                }
            },
            error: (error) => {
                $('#unlink-history').html(`
                    <div class="text-center text-muted">
                        <i class="fa fa-exclamation-triangle"></i> Error loading history
                    </div>
                `);
                console.error(error);
            }
        });
    }

    render_history(history) {
        if (!history || history.length === 0) {
            $('#unlink-history').html(`
                <div class="text-center text-muted">
                    <i class="fa fa-info-circle"></i> No recent unlink operations found
                </div>
            `);
            return;
        }

        let history_html = '';
        history.forEach(item => {
            history_html += `
                <div class="history-item">
                    <div>
                        <span class="badge badge-secondary">UNLINKED</span>
                        <strong>${item.production_item_number || '-'}</strong>
                        ${item.component ? ' - ' + item.component : ''}
                        ${item.size ? ' (Size: ' + item.size + ')' : ''}
                        ${item.tracking_order ? ' [Order: ' + item.tracking_order + ']' : ''}
                    </div>
                    <div class="text-end">
                        <small class="text-muted">
                            ${frappe.datetime.str_to_user(item.unlink_time)}<br>
                            by ${item.unlinked_by || '-'}
                        </small>
                    </div>
                </div>
            `;
        });

        $('#unlink-history').html(history_html);
    }

    // RFID Scanner Methods
    handleRFIDScan = (event) => {
        if (!this.rfidScannerActive) return;

        // Prevent default behavior for scanner input
        if (document.activeElement && document.activeElement.id === 'rfid-input') {
            return; // Let manual input work normally
        }

        // Enter key = end of RFID scan
        if (event.keyCode === 13 || event.key === 'Enter') {
            event.preventDefault();
            if (this.scannedRfidData.trim()) {
                this.processScannedRFID(this.scannedRfidData.trim());
            }
            this.scannedRfidData = '';
            return;
        }

        // Filter out control keys
        if (this.isControlKey(event.key)) {
            return;
        }

        // Accumulate RFID characters
        this.scannedRfidData += event.key;
    }

    isControlKey(key) {
        const controlKeys = [
            'Shift', 'Control', 'Alt', 'Meta', 'CapsLock',
            'Tab', 'Escape', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
            'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'F8', 'F9', 'F10', 'F11', 'F12'
        ];
        return controlKeys.includes(key);
    }

    processScannedRFID(rfidData) {
        // Populate the input field
        $('#rfid-input').val(rfidData);

        // Show scanning feedback
        this.show_loading('RFID scanned, validating...');

        // Trigger existing validation logic
        setTimeout(() => {
            this.check_tag();
        }, 300);
    }

    activateRFIDScanner() {
        if (!this.rfidScannerActive) {
            this.rfidScannerActive = true;
            this.scannedRfidData = '';
            document.addEventListener('keydown', this.handleRFIDScan);
            this.updateScannerStatus('RFID Scanner: Active - Ready to scan');
            console.log('RFID Scanner activated');
        }
    }

    deactivateRFIDScanner() {
        if (this.rfidScannerActive) {
            this.rfidScannerActive = false;
            this.scannedRfidData = '';
            document.removeEventListener('keydown', this.handleRFIDScan);
            this.updateScannerStatus('RFID Scanner: Inactive');
            console.log('RFID Scanner deactivated');
        }
    }

    updateScannerStatus(message) {
        $('#scanner-status small').text(message);
        $('#scanner-status small').removeClass('text-muted text-success text-danger');

        if (message.includes('Active')) {
            $('#scanner-status small').addClass('text-success');
            $('#activate-scanner-btn').html('<i class="fa fa-stop"></i> Deactivate')
                .removeClass('btn-success').addClass('btn-danger');
        } else {
            $('#scanner-status small').addClass('text-muted');
            $('#activate-scanner-btn').html('<i class="fa fa-radio-handheld"></i> Activate Scanner')
                .removeClass('btn-danger').addClass('btn-success');
        }
    }
}