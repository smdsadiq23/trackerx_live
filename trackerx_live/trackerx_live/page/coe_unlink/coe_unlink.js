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
        this.current_tags = [];
        this.selected_items = [];

        // RFID Scanner properties
        this.rfidScannerActive = false;
        this.scanBuffer = '';
        this.scanTimeout = null;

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
        
        this.log_to_console('COE Unlink page initialized');
    }

    create_layout() {
        const html = `
            <div class="coe-unlink-container">
                <!-- Header Section -->
                <div class="page-header">
                    <h2><i class="fa fa-unlink"></i> COE Production Item Unlink</h2>
                    <p>Scan or enter RFID tag numbers (comma separated) to unlink multiple production items</p>
                    <div class="tag-type-info alert alert-warning mt-2" style="background: rgba(255,193,7,0.1);">
                        <i class="fa fa-info-circle"></i> Only <strong>NFC</strong> and <strong>RFID</strong> tag types are eligible for unlinking
                    </div>
                </div>

                <!-- RFID Input Section -->
                <div class="input-section card">
                    <div class="card-body">
                        <div class="form-group">
                            <label for="rfid-input" class="form-label">
                                <i class="fa fa-tags"></i> RFID Tag Numbers (Comma Separated)
                            </label>
                            <div class="input-group input-group-lg mb-3">
                                <span class="input-group-text">
                                    <i class="fa fa-barcode"></i>
                                </span>
                                <input type="text"
                                       id="rfid-input"
                                       class="form-control"
                                       placeholder="Scan multiple RFID tags separated by commas or type manually..."
                                       autocomplete="off">
                                <button class="btn btn-outline-secondary" type="button" id="clear-input-btn" title="Clear all">
                                    <i class="fa fa-times"></i>
                                </button>
                            </div>

                            <div id="scanner-status" class="mb-3 text-center">
                                <small class="text-muted">RFID Scanner: Inactive (Multi-scan enabled)</small>
                            </div>

                            <div class="d-flex gap-3 justify-content-center mb-3 flex-wrap">
                                <button class="btn btn-success btn-lg" id="activate-scanner-btn">
                                    <i class="fa fa-radio-handheld"></i> Activate Scanner
                                </button>
                                <button class="btn btn-primary btn-lg" id="check-tags-btn">
                                    <i class="fa fa-search"></i> Check Tags
                                </button>
                                <button class="btn btn-info btn-lg" id="clear-selection-btn">
                                    <i class="fa fa-eraser"></i> Clear Selection
                                </button>
                            </div>

                            <div class="row text-center mb-3" id="scan-stats" style="display: none;">
                                <div class="col-md-3">
                                    <div class="stat-box">
                                        <h4><span id="total-tags">0</span></h4>
                                        <small>Total Tags</small>
                                    </div>
                                </div>
                                <div class="col-md-3">
                                    <div class="stat-box">
                                        <h4><span id="valid-tags">0</span></h4>
                                        <small>Valid Tags</small>
                                    </div>
                                </div>
                                <div class="col-md-3">
                                    <div class="stat-box">
                                        <h4><span id="eligible-tags">0</span></h4>
                                        <small>Eligible Tags</small>
                                    </div>
                                </div>
                                <div class="col-md-3">
                                    <div class="stat-box">
                                        <h4><span id="selected-items">0</span></h4>
                                        <small>Selected Items</small>
                                    </div>
                                </div>
                            </div>

                            <small class="form-text text-muted text-center d-block">
                                <i class="fa fa-info-circle"></i>
                                Activate scanner and scan RFID tags, or manually enter tag numbers separated by commas
                            </small>
                        </div>
                    </div>
                </div>

                <div id="status-display" class="status-section"></div>

                <div id="items-list" class="items-list-section" style="display: none;">
                    <div class="card">
                        <div class="card-header bg-info text-white d-flex justify-content-between align-items-center">
                            <h5><i class="fa fa-list"></i> Production Items Found</h5>
                            <div>
                                <span class="badge badge-light" id="selected-count">0 selected</span>
                                <button class="btn btn-sm btn-light ms-2" id="select-all-btn">
                                    <i class="fa fa-check-square"></i> Select All
                                </button>
                                <button class="btn btn-sm btn-light ms-1" id="deselect-all-btn">
                                    <i class="fa fa-square"></i> Deselect All
                                </button>
                            </div>
                        </div>
                        <div class="card-body">
                            <div id="items-container" class="items-container"></div>
                            <div class="action-buttons mt-4 text-center">
                                <button class="btn btn-danger btn-lg me-3" id="bulk-unlink-btn" disabled>
                                    <i class="fa fa-unlink"></i> Unlink Selected Items (<span id="unlink-count">0</span>)
                                </button>
                                <button class="btn btn-secondary btn-lg" id="cancel-bulk-btn">
                                    <i class="fa fa-times"></i> Cancel
                                </button>
                            </div>
                        </div>
                    </div>
                </div>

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
                
                <!-- Debug Panel (hidden by default, can be shown with Ctrl+Shift+D) -->
                <div id="debug-panel" class="card mt-4" style="display: none;">
                    <div class="card-header bg-dark text-white">
                        <h5><i class="fa fa-bug"></i> Debug Panel</h5>
                        <button class="btn btn-sm btn-outline-light" id="clear-debug-btn">
                            <i class="fa fa-trash"></i> Clear Logs
                        </button>
                    </div>
                    <div class="card-body">
                        <div id="debug-log" style="height: 200px; overflow-y: auto; font-family: monospace; font-size: 12px; background: #f8f9fa; padding: 10px; border-radius: 5px;"></div>
                    </div>
                </div>
            </div>

            <style>
                .coe-unlink-container {
                    max-width: 1400px;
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

                .tag-type-info {
                    display: inline-block;
                    padding: 8px 16px;
                    border-radius: 20px;
                    font-size: 0.9rem;
                    margin-top: 10px;
                }

                .input-section {
                    margin-bottom: 20px;
                    box-shadow: 0 4px 6px rgba(0, 0, 0, 0.1);
                }

                .input-group-lg .form-control {
                    font-size: 1.2rem;
                    padding: 15px;
                }

                /* Stats styling */
                .stat-box {
                    background: #f8f9fa;
                    padding: 10px;
                    border-radius: 8px;
                    border: 1px solid #dee2e6;
                }

                .stat-box h4 {
                    margin: 0;
                    color: #96BE38;
                    font-weight: bold;
                }

                /* Items list styling */
                .items-container {
                    max-height: 400px;
                    overflow-y: auto;
                    border: 1px solid #dee2e6;
                    border-radius: 8px;
                    padding: 10px;
                }

                .item-card {
                    padding: 15px;
                    margin-bottom: 10px;
                    border: 2px solid #dee2e6;
                    border-radius: 8px;
                    background: #f8f9fa;
                    transition: all 0.2s ease;
                    cursor: pointer;
                }

                .item-card:hover {
                    border-color: #96BE38;
                    background: #f0fff4;
                }

                .item-card.selected {
                    border-color: #dc3545;
                    background: #fff5f5;
                }

                .item-card.ineligible {
                    border-color: #ffc107;
                    background: #fff9e6;
                    opacity: 0.8;
                }

                .item-checkbox {
                    margin-right: 10px;
                }

                .item-info {
                    flex: 1;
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

                .items-list-section .card {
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

                /* Tag type badges */
                .tag-type-badge {
                    font-size: 0.7rem;
                    padding: 2px 6px;
                    margin-left: 5px;
                    border-radius: 3px;
                }

                .tag-type-nfc {
                    background: #17a2b8;
                    color: white;
                }

                .tag-type-rfid {
                    background: #28a745;
                    color: white;
                }

                .tag-type-other {
                    background: #6c757d;
                    color: white;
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

                    .items-container {
                        max-height: 300px;
                    }

                    .stat-box {
                        margin-bottom: 10px;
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
            if (e.which === 13) {
                e.preventDefault();
                self.check_tags();
            }
        });

        $('#check-tags-btn').on('click', function() {
            self.check_tags();
        });

        $('#clear-input-btn').on('click', function() {
            $('#rfid-input').val('').focus();
            self.updateStats(0, 0, 0, 0);
        });

        // Selection buttons
        $('#select-all-btn').on('click', function() {
            self.selectAllItems(true);
        });

        $('#deselect-all-btn').on('click', function() {
            self.selectAllItems(false);
        });

        $('#clear-selection-btn').on('click', function() {
            self.clearSelection();
        });

        // Action buttons
        $('#bulk-unlink-btn').on('click', function() {
            self.bulk_unlink_items();
        });

        $('#cancel-bulk-btn').on('click', function() {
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

        // Debug panel events
        $('#clear-debug-btn').on('click', function() {
            $('#debug-log').empty();
        });

        setTimeout(() => {
            $('#rfid-input').focus();
        }, 500);
    }

    setup_shortcuts() {
        const self = this;

        $(document).on('keydown', function(e) {
            // Ctrl+Shift+D to toggle debug panel
            if (e.ctrlKey && e.shiftKey && e.key === 'D') {
                e.preventDefault();
                $('#debug-panel').toggle();
                self.log_to_console('Debug panel toggled');
            }
            
            if (e.ctrlKey && e.key === 'a' && $('#items-list').is(':visible')) {
                e.preventDefault();
                self.selectAllItems(true);
            }
            if (e.which === 116) {
                e.preventDefault();
                $('#rfid-input').focus().select();
            }
            if (e.which === 27) {
                self.reset_form();
            }
        });
    }

    check_tags() {
        const tag_input = $('#rfid-input').val().trim();

        if (!tag_input) {
            this.show_error('Please enter tag numbers');
            return;
        }

        const tag_numbers = tag_input.split(',')
            .map(tag => tag.trim())
            .filter(tag => tag.length > 0);

        if (tag_numbers.length === 0) {
            this.show_error('No valid tag numbers found');
            return;
        }

        this.current_tags = tag_numbers;
        this.log_to_console(`Checking ${tag_numbers.length} tags: ${tag_numbers.join(', ')}`);
        this.show_loading(`Checking ${tag_numbers.length} tag(s)...`);

        this.updateStats(tag_numbers.length, 0, 0, 0);

        this.validate_multiple_tags(tag_numbers);
    }

    validate_multiple_tags(tag_numbers) {
        const self = this;
        this.selected_items = [];
        
        $('#items-container').empty();
        $('#items-list').hide();
        
        this.show_loading(`Validating ${tag_numbers.length} tag(s)...`);
        this.log_to_console(`Calling validate_multiple_tags API with tags: ${tag_numbers.join(', ')}`);
        
        frappe.call({
            method: 'trackerx_live.trackerx_live.api.coe_unlink.validate_multiple_tags',
            args: { tag_numbers: tag_numbers.join(',') },
            callback: (response) => {
                self.log_to_console(`validate_multiple_tags response received:`, response);
                
                if (response.message?.success) {
                    const results = response.message.results;
                    let eligibleTags = 0;
                    
                    results.forEach(result => {
                        self.log_to_console(`Tag ${result.tag_number} result:`, result);
                        
                        if (result.success && result.eligible) {
                            eligibleTags++;
                            const item = result.production_item;
                            item.tag_number = result.tag_number;
                            item.selected = true;
                            self.selected_items.push(item);
                            
                            self.add_item_to_list(item, result.tag_number, true);
                        } else if (result.success && !result.eligible) {
                            const item = result.production_item;
                            item.tag_number = result.tag_number;
                            self.add_ineligible_tag_to_list(item, result.tag_number, result.error);
                        } else {
                            self.add_invalid_tag_to_list(result.tag_number, result.error);
                        }
                    });
                    
                    self.updateStats(tag_numbers.length, response.message.valid_tags, response.message.eligible_tags, self.selected_items.length);
                    
                    if (eligibleTags > 0) {
                        $('#items-list').slideDown();
                        self.updateBulkUnlinkButton();
                        self.show_success(`${eligibleTags} eligible tag(s) found out of ${tag_numbers.length} total tags`);
                        self.log_to_console(`Found ${eligibleTags} eligible tags`);
                    } else {
                        self.show_error('No eligible tags found. Only NFC and RFID tags can be unlinked.');
                        self.log_to_console('No eligible tags found');
                    }
                } else {
                    const errorMsg = response.message?.error || 'Failed to validate tags';
                    self.log_to_console(`Validation failed: ${errorMsg}`, response.message);
                    self.show_detailed_error('Tag Validation Failed', errorMsg, response.message);
                    self.log_to_frappe_error('validate_multiple_tags', errorMsg, { 
                        tag_numbers, 
                        response: response.message 
                    });
                }
            },
            error: (error) => {
                const errorMsg = 'System error during tag validation';
                self.log_to_console(`AJAX error: ${errorMsg}`, error);
                self.show_detailed_error('System Error', errorMsg, { error: error.message || String(error) });
                self.log_to_frappe_error('validate_multiple_tags', errorMsg, { 
                    tag_numbers, 
                    error: error.message || String(error) 
                });
            }
        });
    }

    add_item_to_list(item, tag_number, eligible = true) {
        // Determine tag type badge
        const tagType = (item.tag_type || '').toUpperCase();
        let tagTypeBadge = '';
        if (tagType === 'NFC') {
            tagTypeBadge = '<span class="tag-type-badge tag-type-nfc">NFC</span>';
        } else if (tagType === 'RFID') {
            tagTypeBadge = '<span class="tag-type-badge tag-type-rfid">RFID</span>';
        } else if (tagType) {
            tagTypeBadge = `<span class="tag-type-badge tag-type-other">${tagType}</span>`;
        }

        const item_html = `
            <div class="item-card ${eligible ? '' : 'ineligible'}" data-tag="${tag_number}">
                <div class="d-flex align-items-center">
                    <input type="checkbox" class="item-checkbox" data-tag="${tag_number}" ${eligible ? 'checked' : 'disabled'}>
                    <div class="item-info">
                        <div class="d-flex justify-content-between">
                            <div>
                                <strong>${item.production_item_number || '-'}</strong>
                                ${tagTypeBadge}
                                <span class="badge badge-success ms-2">${eligible ? 'ELIGIBLE' : 'INELIGIBLE'}</span>
                            </div>
                            <small class="text-muted">Tag: ${tag_number}</small>
                        </div>
                        <div class="row mt-2">
                            <div class="col-md-4">
                                <small><strong>Component:</strong> ${item.component || '-'}</small>
                            </div>
                            <div class="col-md-4">
                                <small><strong>Size:</strong> ${item.size || '-'}</small>
                            </div>
                            <div class="col-md-4">
                                <small><strong>Status:</strong> ${item.status || '-'}</small>
                            </div>
                        </div>
                        <div class="row mt-1">
                            <div class="col-md-6">
                                <small><strong>Tracking Order:</strong> ${item.tracking_order || '-'}</small>
                            </div>
                            <div class="col-md-6">
                                <small><strong>Operation:</strong> ${item.current_operation || '-'}</small>
                            </div>
                        </div>
                        ${!eligible ? `
                        <div class="mt-2">
                            <small class="text-warning"><i class="fa fa-exclamation-triangle"></i> Only NFC and RFID tags can be unlinked</small>
                        </div>
                        ` : ''}
                    </div>
                </div>
            </div>
        `;

        $('#items-container').append(item_html);

        // Only bind checkbox events for eligible items
        if (eligible) {
            $(`.item-checkbox[data-tag="${tag_number}"]`).on('change', (e) => {
                const isChecked = $(e.target).is(':checked');
                const tag = $(e.target).data('tag');
                this.toggleItemSelection(tag, isChecked);
            });

            // Toggle selection on card click
            $(`.item-card[data-tag="${tag_number}"]`).on('click', (e) => {
                if (!$(e.target).is('input') && !$(e.target).is('a')) {
                    const checkbox = $(`.item-checkbox[data-tag="${tag_number}"]`);
                    const isChecked = !checkbox.is(':checked');
                    checkbox.prop('checked', isChecked).trigger('change');
                }
            });
        }
    }

    add_ineligible_tag_to_list(item, tag_number, error) {
        // Determine tag type badge
        const tagType = (item.tag_type || '').toUpperCase();
        let tagTypeBadge = '';
        if (tagType === 'NFC') {
            tagTypeBadge = '<span class="tag-type-badge tag-type-nfc">NFC</span>';
        } else if (tagType === 'RFID') {
            tagTypeBadge = '<span class="tag-type-badge tag-type-rfid">RFID</span>';
        } else if (tagType) {
            tagTypeBadge = `<span class="tag-type-badge tag-type-other">${tagType}</span>`;
        }

        const item_html = `
            <div class="item-card ineligible" data-tag="${tag_number}">
                <div class="d-flex align-items-center">
                    <input type="checkbox" class="item-checkbox" disabled style="opacity: 0.5;">
                    <div class="item-info">
                        <div class="d-flex justify-content-between">
                            <div>
                                <strong>${item.production_item_number || '-'}</strong>
                                ${tagTypeBadge}
                                <span class="badge badge-warning ms-2">INELIGIBLE</span>
                            </div>
                            <small class="text-muted">Tag: ${tag_number}</small>
                        </div>
                        <div class="row mt-2">
                            <div class="col-md-4">
                                <small><strong>Component:</strong> ${item.component || '-'}</small>
                            </div>
                            <div class="col-md-4">
                                <small><strong>Size:</strong> ${item.size || '-'}</small>
                            </div>
                            <div class="col-md-4">
                                <small><strong>Status:</strong> ${item.status || '-'}</small>
                            </div>
                        </div>
                        <div class="row mt-1">
                            <div class="col-md-6">
                                <small><strong>Tracking Order:</strong> ${item.tracking_order || '-'}</small>
                            </div>
                            <div class="col-md-6">
                                <small><strong>Operation:</strong> ${item.current_operation || '-'}</small>
                            </div>
                        </div>
                        <div class="mt-2">
                            <small class="text-warning"><i class="fa fa-exclamation-triangle"></i> ${error || 'Tag type not eligible for unlinking'}</small>
                        </div>
                    </div>
                </div>
            </div>
        `;

        $('#items-container').append(item_html);
    }

    add_invalid_tag_to_list(tag_number, error) {
        const item_html = `
            <div class="item-card" style="opacity: 0.7;">
                <div class="d-flex align-items-center">
                    <input type="checkbox" class="item-checkbox" disabled style="opacity: 0.5;">
                    <div class="item-info">
                        <div class="d-flex justify-content-between">
                            <div>
                                <strong class="text-muted">INVALID TAG</strong>
                                <span class="badge badge-danger ms-2">NOT FOUND</span>
                            </div>
                            <small class="text-muted">Tag: ${tag_number}</small>
                        </div>
                        <div class="mt-2">
                            <small class="text-danger"><i class="fa fa-exclamation-triangle"></i> ${error || 'Tag not found or inactive'}</small>
                        </div>
                    </div>
                </div>
            </div>
        `;

        $('#items-container').append(item_html);
    }

    toggleItemSelection(tag, isSelected) {
        const itemIndex = this.selected_items.findIndex(item => item.tag_number === tag);
        if (itemIndex > -1) {
            this.selected_items[itemIndex].selected = isSelected;
            
            $(`.item-card[data-tag="${tag}"]`).toggleClass('selected', isSelected);
            
            const selectedCount = this.selected_items.filter(item => item.selected).length;
            this.updateSelectedCount(selectedCount);
            this.updateBulkUnlinkButton();
        }
    }

    selectAllItems(select) {
        $('.item-checkbox:not(:disabled)').prop('checked', select).trigger('change');
    }

    updateSelectedCount(count) {
        $('#selected-count').text(`${count} selected`);
        $('#unlink-count').text(count);
    }

    updateBulkUnlinkButton() {
        const selectedCount = this.selected_items.filter(item => item.selected).length;
        const btn = $('#bulk-unlink-btn');
        const countSpan = $('#unlink-count');
        
        countSpan.text(selectedCount);
        
        if (selectedCount > 0) {
            btn.prop('disabled', false);
        } else {
            btn.prop('disabled', true);
        }
    }

    updateStats(total, valid, eligible, selected) {
        $('#total-tags').text(total);
        $('#valid-tags').text(valid);
        $('#eligible-tags').text(eligible);
        $('#selected-items').text(selected);
        
        if (total > 0) {
            $('#scan-stats').show();
        } else {
            $('#scan-stats').hide();
        }
    }

    bulk_unlink_items() {
        const selectedItems = this.selected_items.filter(item => item.selected);
        
        if (selectedItems.length === 0) {
            this.show_error('No items selected for unlinking');
            return;
        }

        const tag_numbers = selectedItems.map(item => item.tag_number);
        const item_numbers = selectedItems.map(item => item.production_item_number || item.id).join(', ');
        
        this.log_to_console(`Starting bulk unlink for ${selectedItems.length} items: ${tag_numbers.join(', ')}`);
        
        frappe.confirm(
            `Are you sure you want to unlink ${selectedItems.length} production item(s)?<br>
            Items: ${item_numbers}<br><br>
            This action cannot be undone.`,
            () => {
                this.show_loading(`Unlinking ${selectedItems.length} item(s)...`);
                this.log_to_console(`Calling bulk_coe_unlink_production_items API with tags: ${tag_numbers.join(', ')}`);

                frappe.call({
                    method: 'trackerx_live.trackerx_live.api.coe_unlink.bulk_coe_unlink_production_items',
                    args: { tag_numbers: tag_numbers.join(',') },
                    callback: (response) => {
                        this.log_to_console(`bulk_coe_unlink_production_items response:`, response.message);
                        
                        if (response.message?.success) {
                            this.log_to_console(`Bulk unlink successful: ${response.message.successful_count} items unlinked`);
                            this.show_bulk_success_result(response.message, selectedItems.length);
                            this.add_bulk_to_history(response.message);
                        } else {
                            // Check if there are failed items with specific errors
                            if (response.message?.failed_items && response.message.failed_items.length > 0) {
                                const failedErrors = response.message.failed_items
                                    .map(item => `• Tag ${item.tag_number}: ${item.error}`)
                                    .join('<br>');
                                
                                this.log_to_console(`Bulk unlink partial failure: ${response.message.failed_count} failed items`);
                                this.show_detailed_error(
                                    'Partial Unlink Failure',
                                    `${response.message.successful_count || 0} item(s) unlinked successfully, but ${response.message.failed_count || 0} failed:<br><br>${failedErrors}`,
                                    response.message
                                );
                            } else {
                                const errorMsg = response.message?.error || 'Bulk unlink operation failed';
                                this.log_to_console(`Bulk unlink failed: ${errorMsg}`);
                                this.show_detailed_error('Unlink Failed', errorMsg, response.message);
                            }
                            
                            this.log_to_frappe_error('bulk_coe_unlink_production_items', 'Bulk unlink failed', {
                                tag_numbers,
                                selected_items: selectedItems,
                                response: response.message
                            });
                        }
                    },
                    error: (error) => {
                        const errorMsg = 'System error during bulk unlink operation';
                        this.log_to_console(`AJAX error in bulk unlink: ${errorMsg}`, error);
                        this.show_detailed_error('System Error', errorMsg, { 
                            error: error.message || String(error),
                            tag_numbers 
                        });
                        this.log_to_frappe_error('bulk_coe_unlink_production_items', errorMsg, {
                            tag_numbers,
                            selected_items: selectedItems,
                            error: error.message || String(error)
                        });
                    }
                });
            }
        );
    }

    show_bulk_success_result(data, count) {
        $('#status-display').html(`
            <div class="alert alert-success">
                <h5><i class="fa fa-check-circle"></i> Bulk Unlink Successful!</h5>
                <p><strong>${count} item(s) unlinked successfully</strong></p>
                <p><strong>Time:</strong> ${frappe.datetime.str_to_user(data.timestamp)}</p>
                <div class="mt-3">
                    <strong>Unlinked Items:</strong>
                    <ul class="mt-2">
                        ${data.unlinked_items.map(item => 
                            `<li>${item.production_item_number || item.production_item_id} - ${item.component || ''} (Tag: ${item.tag_number}, Type: ${item.tag_type || 'N/A'})</li>`
                        ).join('')}
                    </ul>
                </div>
            </div>
        `);

        $('#items-list').slideUp();

        // Auto-reset after 5 seconds
        setTimeout(() => {
            this.reset_form();
        }, 5000);
    }

    show_loading(message) {
        $('#status-display').html(`
            <div class="alert alert-info">
                <i class="fa fa-spinner fa-spin"></i> ${message}
            </div>
        `);
    }

    show_success(message) {
        $('#status-display').html(`
            <div class="alert alert-success">
                <i class="fa fa-check-circle"></i> ${message}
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

    show_detailed_error(title, message, details = null, additionalInfo = '') {
        this.log_to_console(`ERROR: ${title} - ${message}`, details);
        
        let detailsHtml = '';
        
        if (details) {
            try {
                const formattedDetails = JSON.stringify(details, null, 2)
                    .replace(/\n/g, '<br>')
                    .replace(/ /g, '&nbsp;');
                detailsHtml = `
                    <div class="mt-3">
                        <small><strong>Error Details:</strong></small>
                        <div class="bg-light p-2 mt-1 border rounded" style="font-family: monospace; font-size: 0.85rem; max-height: 200px; overflow-y: auto;">
                            ${formattedDetails}
                        </div>
                    </div>
                `;
            } catch (e) {
                detailsHtml = `
                    <div class="mt-3">
                        <small><strong>Error Details:</strong> ${String(details)}</small>
                    </div>
                `;
            }
        }

        const errorHtml = `
            <div class="alert alert-danger">
                <h5><i class="fa fa-exclamation-triangle"></i> ${title}</h5>
                <p>${message}</p>
                ${additionalInfo ? `<p>${additionalInfo}</p>` : ''}
                ${detailsHtml}
                <div class="mt-3">
                    <button class="btn btn-sm btn-outline-danger" id="copy-error-details">
                        <i class="fa fa-copy"></i> Copy Error Details
                    </button>
                    <button class="btn btn-sm btn-outline-secondary ms-2" id="retry-operation">
                        <i class="fa fa-refresh"></i> Retry
                    </button>
                </div>
            </div>
        `;

        $('#status-display').html(errorHtml);

        $('#copy-error-details').on('click', () => {
            const errorData = {
                title: title,
                message: message,
                details: details,
                timestamp: new Date().toISOString(),
                user: frappe.session.user
            };
            
            const errorText = JSON.stringify(errorData, null, 2);
            
            navigator.clipboard.writeText(errorText).then(() => {
                frappe.show_alert({
                    message: 'Error details copied to clipboard',
                    indicator: 'green'
                }, 3);
            }).catch(err => {
                console.error('Failed to copy error details:', err);
            });
        });

        $('#retry-operation').on('click', () => {
            this.bulk_unlink_items();
        });
    }

    clearSelection() {
        $('#rfid-input').val('').focus();
        $('#items-list').hide();
        $('#status-display').empty();
        this.current_tags = [];
        this.selected_items = [];
        this.updateStats(0, 0, 0, 0);
    }

    reset_form() {
        this.clearSelection();
        
        // Reactivate scanner for next scan
        setTimeout(() => {
            this.activateRFIDScanner();
        }, 500);
    }

    add_bulk_to_history(data) {
        if (data.unlinked_items && data.unlinked_items.length > 0) {
            data.unlinked_items.forEach(item => {
                const history_item = `
                    <div class="history-item">
                        <div>
                            <span class="badge badge-success">BULK UNLINK</span>
                            <strong>${item.production_item_number || item.production_item_id}</strong>
                            ${item.component ? ' - ' + item.component : ''}
                            ${item.size ? ' (Size: ' + item.size + ')' : ''}
                            <small class="text-muted ms-2">(${item.tag_type || 'N/A'})</small>
                        </div>
                        <small class="text-muted">${frappe.datetime.str_to_user(data.timestamp)}</small>
                    </div>
                `;

                $('#unlink-history').prepend(history_item);
            });

            $('#unlink-history .text-center').remove();
        }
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
                    const errorMsg = response.message?.error || 'Failed to load history';
                    $('#unlink-history').html(`
                        <div class="text-center text-muted">
                            <i class="fa fa-exclamation-triangle"></i> ${errorMsg}
                        </div>
                    `);
                    this.log_to_frappe_error('get_recent_unlink_history', errorMsg, {
                        response: response.message
                    });
                }
            },
            error: (error) => {
                const errorMsg = 'Error loading history';
                $('#unlink-history').html(`
                    <div class="text-center text-muted">
                        <i class="fa fa-exclamation-triangle"></i> ${errorMsg}
                    </div>
                `);
                this.log_to_frappe_error('get_recent_unlink_history', errorMsg, {
                    error: error.message || String(error)
                });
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
            return;
        }

        // Check for comma (scanner might send comma as separator)
        if (event.key === ',' || event.keyCode === 188) {
            event.preventDefault();
            this.processScannedTag();
            return;
        }

        // Enter key = end of RFID scan session
        if (event.keyCode === 13 || event.key === 'Enter') {
            event.preventDefault();
            if (this.scanBuffer.trim()) {
                this.processScannedTag();
            }
            // Auto-focus input field after scanning
            setTimeout(() => {
                $('#rfid-input').focus();
            }, 100);
            return;
        }

        // Filter out control keys
        if (this.isControlKey(event.key)) {
            return;
        }

        // Add to buffer
        this.scanBuffer += event.key;
        
        // Clear previous timeout
        if (this.scanTimeout) {
            clearTimeout(this.scanTimeout);
        }
        
        // Set timeout to process tag if there's a pause (for scanners that don't send separator)
        this.scanTimeout = setTimeout(() => {
            if (this.scanBuffer.trim()) {
                this.processScannedTag();
            }
        }, 300);
    }

    processScannedTag() {
        if (!this.scanBuffer.trim()) return;

        const currentInput = $('#rfid-input').val().trim();
        const newTag = this.scanBuffer.trim();
        
        // Update input field
        if (currentInput) {
            $('#rfid-input').val(currentInput + ', ' + newTag);
        } else {
            $('#rfid-input').val(newTag);
        }

        // Show scanning feedback
        const tagCount = $('#rfid-input').val().split(',').filter(t => t.trim()).length;
        this.show_success(`Tag scanned! Total tags: ${tagCount}`);

        // Clear buffer
        this.scanBuffer = '';
        
        // Auto-check if we have enough tags
        if (tagCount >= 5) {
            setTimeout(() => {
                this.check_tags();
            }, 1000);
        }
    }

    isControlKey(key) {
        const controlKeys = [
            'Shift', 'Control', 'Alt', 'Meta', 'CapsLock',
            'Tab', 'Escape', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
            'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'F8', 'F9', 'F10', 'F11', 'F12'
        ];
        return controlKeys.includes(key);
    }

    activateRFIDScanner() {
        if (!this.rfidScannerActive) {
            this.rfidScannerActive = true;
            this.scanBuffer = '';
            document.addEventListener('keydown', this.handleRFIDScan);
            this.updateScannerStatus('RFID Scanner: Active - Ready for multi-scan (comma separated)');
            this.log_to_console('RFID Multi-Scanner activated');
        }
    }

    deactivateRFIDScanner() {
        if (this.rfidScannerActive) {
            this.rfidScannerActive = false;
            this.scanBuffer = '';
            if (this.scanTimeout) {
                clearTimeout(this.scanTimeout);
                this.scanTimeout = null;
            }
            document.removeEventListener('keydown', this.handleRFIDScan);
            this.updateScannerStatus('RFID Scanner: Inactive (Multi-scan enabled)');
            this.log_to_console('RFID Scanner deactivated');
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

    // Console logging utility
    log_to_console(message, data = null) {
        const timestamp = new Date().toISOString().split('T')[1].split('.')[0];
        const logEntry = `[${timestamp}] ${message}`;
        
        console.log(logEntry, data || '');
        
        // Also log to debug panel if visible
        if ($('#debug-panel').is(':visible')) {
            let debugHtml = `<div style="border-bottom: 1px solid #dee2e6; padding: 2px 0;">
                <span style="color: #6c757d;">${timestamp}</span> ${message}`;
            
            if (data) {
                try {
                    debugHtml += `<pre style="margin: 5px 0 0 10px; font-size: 11px; color: #495057;">${JSON.stringify(data, null, 2)}</pre>`;
                } catch (e) {
                    debugHtml += `<div style="margin: 5px 0 0 10px; font-size: 11px; color: #dc3545;">${String(data)}</div>`;
                }
            }
            
            debugHtml += `</div>`;
            
            $('#debug-log').append(debugHtml);
            $('#debug-log').scrollTop($('#debug-log')[0].scrollHeight);
        }
    }

    // Frappe error logging
    log_to_frappe_error(method_name, error_message, context = {}) {
        try {
            const error_context = {
                method: method_name,
                error: error_message,
                page: 'coe-unlink',
                user: frappe.session.user,
                timestamp: new Date().toISOString(),
                browser: navigator.userAgent,
                url: window.location.href,
                ...context
            };

            this.log_to_console(`Logging to Frappe error log: ${method_name} - ${error_message}`, error_context);

            frappe.call({
                method: 'frappe.utils.logger.error_log',
                args: {
                    title: `COE Unlink Error - ${method_name}`,
                    message: error_message,
                    method: method_name,
                    context: JSON.stringify(error_context, null, 2),
                    traceback: JSON.stringify(error_context, null, 2)
                },
                async: true,
                silent: true
            }).catch(e => {
                this.log_to_console('Failed to log error to Frappe:', e);
            });

        } catch (logging_error) {
            this.log_to_console('Error while trying to log error:', logging_error);
        }
    }
}