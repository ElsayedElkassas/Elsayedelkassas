<?php
/**
 * Outputs the Socius Finance site. Loaded by socius-landing.php for the chosen page.
 */

if ( ! defined( 'ABSPATH' ) ) {
	exit;
}

$socius_lp_html = file_get_contents( plugin_dir_path( __FILE__ ) . 'site.html' );
if ( false === $socius_lp_html ) {
	wp_die( 'The Socius Finance site file is missing. Reinstall the plugin.' );
}

$socius_lp_email = get_option( 'socius_lp_email', '' );
if ( $socius_lp_email && is_email( $socius_lp_email ) ) {
	$socius_lp_html = str_replace( 'info@example.com', $socius_lp_email, $socius_lp_html );
}

status_header( 200 );
header( 'Content-Type: text/html; charset=utf-8' );
echo $socius_lp_html; // phpcs:ignore WordPress.Security.EscapeOutput -- bundled, trusted file.
exit;
