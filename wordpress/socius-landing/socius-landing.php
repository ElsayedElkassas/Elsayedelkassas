<?php
/**
 * Plugin Name:       Socius Finance Landing Page
 * Description:       Shows the Socius Finance website on a page of your choice, without your theme's header and footer. Settings > Socius landing page.
 * Version:           1.0.0
 * Requires at least: 5.0
 * Requires PHP:      7.2
 * Author:            Socius Finance
 * License:           GPL-2.0-or-later
 * Text Domain:       socius-landing
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

define( 'SOCIUS_LP_TEMPLATE', 'socius-landing-page' );

/* The page template also appears in the Template dropdown of classic themes. */
add_filter(
	'theme_page_templates',
	function ( $templates ) {
		$templates[ SOCIUS_LP_TEMPLATE ] = 'Socius Finance landing page';
		return $templates;
	}
);

/* Serve the site on the chosen page, or on any page that uses the template. */
add_filter(
	'template_include',
	function ( $template ) {
		if ( ! is_page() ) {
			return $template;
		}
		$page_id  = (int) get_queried_object_id();
		$selected = (int) get_option( 'socius_lp_page_id', 0 );
		if ( ( $selected && $page_id === $selected ) || get_page_template_slug( $page_id ) === SOCIUS_LP_TEMPLATE ) {
			return plugin_dir_path( __FILE__ ) . 'template.php';
		}
		return $template;
	},
	99
);

/* Settings, also editable through the REST API at /wp-json/wp/v2/settings. */
add_action(
	'init',
	function () {
		register_setting(
			'socius_lp',
			'socius_lp_page_id',
			array(
				'type'              => 'integer',
				'sanitize_callback' => 'absint',
				'default'           => 0,
				'show_in_rest'      => true,
			)
		);
		register_setting(
			'socius_lp',
			'socius_lp_email',
			array(
				'type'              => 'string',
				'sanitize_callback' => 'sanitize_email',
				'default'           => '',
				'show_in_rest'      => true,
			)
		);
	}
);

add_action(
	'admin_menu',
	function () {
		add_options_page( 'Socius landing page', 'Socius landing page', 'manage_options', 'socius-landing', 'socius_lp_settings_page' );
	}
);

add_filter(
	'plugin_action_links_' . plugin_basename( __FILE__ ),
	function ( $links ) {
		array_unshift( $links, '<a href="' . esc_url( admin_url( 'options-general.php?page=socius-landing' ) ) . '">Settings</a>' );
		return $links;
	}
);

function socius_lp_settings_page() {
	if ( ! current_user_can( 'manage_options' ) ) {
		return;
	}
	$page_id = (int) get_option( 'socius_lp_page_id', 0 );
	?>
	<div class="wrap">
		<h1>Socius landing page</h1>
		<form method="post" action="options.php">
			<?php settings_fields( 'socius_lp' ); ?>
			<table class="form-table" role="presentation">
				<tr>
					<th scope="row"><label for="socius_lp_page_id">Show the site on</label></th>
					<td>
						<?php
						wp_dropdown_pages(
							array(
								'name'              => 'socius_lp_page_id',
								'id'                => 'socius_lp_page_id',
								'selected'          => $page_id,
								'show_option_none'  => 'Choose a page',
								'option_none_value' => 0,
							)
						);
						?>
						<p class="description">This page shows the full Socius Finance site instead of your theme. To make it your homepage, also choose it under Settings &gt; Reading &gt; Your homepage displays &gt; A static page.</p>
						<?php if ( $page_id ) : ?>
							<p><a href="<?php echo esc_url( get_permalink( $page_id ) ); ?>" target="_blank" rel="noopener">View the page</a></p>
						<?php endif; ?>
					</td>
				</tr>
				<tr>
					<th scope="row"><label for="socius_lp_email">Contact email</label></th>
					<td>
						<input type="email" class="regular-text" id="socius_lp_email" name="socius_lp_email" value="<?php echo esc_attr( get_option( 'socius_lp_email', '' ) ); ?>" placeholder="you@yourdomain.com">
						<p class="description">Requests from the contact form are addressed to this email, and it is shown on the site.</p>
					</td>
				</tr>
			</table>
			<?php submit_button(); ?>
		</form>
	</div>
	<?php
}
