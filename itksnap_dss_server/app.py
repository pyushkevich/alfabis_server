#!/usr/bin/env python
import web,sys
import markdown
import json
import os
import re
import math
import importlib.resources
import pathlib
import shutil
import hashlib
import csv
import io
import glob
import uuid
import mimetypes
import httplib2
import time
import datetime
import argparse
import tempfile
import traceback
from pprint import pprint
from os import walk
from os.path import basename
from oauth2client import client
from apiclient.discovery import build
from git import Repo
from git import Git

# Command-line configuration. Each flag falls back to the corresponding
# environment variable (handy for Docker/systemd deployments where env vars
# are the natural fit), which falls back to a built-in default; a CLI flag
# always wins if given. Run with --help to see this list at any time --
# that's the point of having it here instead of only in scattered os.environ
# reads below.
parser = argparse.ArgumentParser(description="ITK-SNAP DSS (alfabis) server")
parser.add_argument("--server", action="store_true",
  help="Run as a stand-alone server (otherwise expose `application` for a WSGI server)")
parser.add_argument("--port", type=int, default=8080,
  help="Port for the stand-alone server (default: 8080)")
parser.add_argument("--sqlite-path", default=os.environ.get('ALFABIS_SQLITE_PATH', 'datastore/alfabis.sqlite3'),
  help="Path to the SQLite database file [env: ALFABIS_SQLITE_PATH] (default: datastore/alfabis.sqlite3)")
parser.add_argument("--datastore-root", default=os.environ.get('ALFABIS_DATASTORE_ROOT', 'datastore'),
  help="Root directory for uploaded/generated files [env: ALFABIS_DATASTORE_ROOT] (default: datastore)")
parser.add_argument("--cookie-domain", default=os.environ.get('ALFABIS_COOKIE_DOMAIN', 'dss.itksnap.org'),
  help="Session cookie Domain attribute; pass '' for a host-only cookie, needed when testing "
       "against localhost/127.0.0.1 [env: ALFABIS_COOKIE_DOMAIN] (default: dss.itksnap.org)")
parser.add_argument("--noauth", action="store_true", default="ALFABIS_NOAUTH" in os.environ,
  help="Bypass login entirely, auto-logged-in as a sysadmin test user -- local dev/testing "
       "only, never use in production [env: ALFABIS_NOAUTH]")
parser.add_argument("--google-clientsecret", default=os.environ.get('ALFABIS_GOOGLE_CLIENTSECRET'),
  help="Path to the Google OAuth2 client_secret.json, required for browser login "
       "[env: ALFABIS_GOOGLE_CLIENTSECRET]")

# parse_known_args (not parse_args) so that when this file is imported as a
# WSGI module -- e.g. by uWSGI, which leaves its OWN launch flags (--http,
# --module, etc.) in sys.argv -- argparse doesn't choke on flags it doesn't
# own and abort the worker at import time.
pargs, _unused_args = parser.parse_known_args()

# Needed for session support
web.config.debug = False

# Session support
web.config.session_parameters['cookie_name'] = 'webpy_session_id'

# The cookie domain defaults to the production value but can be overridden (e.g.
# to a blank value for host-only cookies during local/test runs against localhost,
# where a Domain=dss.itksnap.org cookie would never be sent back by the client)
cookie_domain = pargs.cookie_domain
if cookie_domain:
  web.config.session_parameters['cookie_domain'] = cookie_domain

web.config.session_parameters['timeout'] = 31536000
web.config.session_parameters['ignore_expiry'] = True
web.config.session_parameters['ignore_change_ip'] = True
web.config.session_parameters['secret_key'] = 'Hdx1ym849Zj5Dg3gB8A0'
web.config.session_parameters['expired_message'] = 'Session expired'

# URL mapping
urls = (
  r'/', 'index',
  r"/token", "TokenRequest",
  r"/acceptterms", "AcceptTermsRequest",
  r"/logout", "LogoutPage",
  r"/services", "ServicesPage",
  r"/admin", "AdminPage",
  r"/admintickets", "AdminTicketsPage",
  r"/adminservices", "AdminServicesPage",
  r"/admin/tickets/(\d+)/detail", "AdminTicketsDetailPage",
  r"/about", "AboutPage",
  r"/api/login", "LoginAPI",
  r"/api/oauth2cb", "OAuthCallbackAPI",
  r"/api/token", "TokenAPI",
  r"/api/services", "ServicesAPI",
  r"/api/services/([a-f0-9]+)/detail", "ServicesDetailAPI",
  r"/api/services/([a-f0-9]+)/stats", "ServicesStatsAPI",
  r"/api/tickets", "TicketsAPI",
  r"/api/tickets/(\d+)/files/(input|results)", "TicketFilesAPI",
  r"/api/tickets/(\d+)/files/(input|results)/(\d+)", "TicketFileDownloadAPI",
  r"/api/tickets/(\d+)/status", "TicketStatusAPI",
  r"/api/tickets/(\d+)/log", "TicketLogAPI",
  r"/api/tickets/(\d+)/progress", "TicketProgressAPI",
  r"/api/tickets/(\d+)/queuepos", "TicketQueuePositionAPI",
  r"/api/tickets/(\d+)/detail", "TicketDetailAPI",
  r"/api/tickets/(\d+)/delete", "TicketDeleteAPI",
  r"/api/tickets/(\d+)/retry", "TicketRetryAPI",
  r"/api/tickets/(\d+)/params", "TicketParamsAPI",
  r"/api/tickets/logs/(\d+)/attachments", "TicketLogAttachmentAPI",
  r"/api/pro/services", "ProviderServicesAPI",
  r"/api/pro/services/([a-f0-9]+)/claims", "ProviderServiceClaimsAPI",
  r"/api/pro/services/claims", "ProviderMultipleServiceClaimsAPI",
  r"/api/pro/services/available", "ProviderMultipleServiceAvailableAPI",
  r"/api/pro/tickets/(\d+)/files/(input|results)", "ProviderTicketFilesAPI",
  r"/api/pro/tickets/(\d+)/files/(input|results)/(\d+)", "ProviderTicketFileDownloadAPI",
  r"/api/pro/tickets/(\d+)/files/stages/([A-Za-z_][A-Za-z0-9_\-]*)", "ProviderTicketStageFilesAPI",
  r"/api/pro/tickets/(\d+)/files/stages/([A-Za-z_][A-Za-z0-9_\-]*)/(\d+)", "ProviderTicketStageFilesAPI",
  r"/api/pro/tickets/(\d+)/claim", "ProviderTicketClaimAPI",
  r"/api/pro/tickets/(\d+)/status", "ProviderTicketStatusAPI",
  r"/api/pro/tickets/(\d+)/(error|warning|info|log)", "ProviderTicketLogAPI",
  r"/api/pro/tickets/(\d+)/attachments", "ProviderTicketAttachmentAPI",
  r"/api/pro/tickets/(\d+)/progress", "ProviderTicketProgressAPI",
  r"/api/pro/tickets/(\d+)/params", "ProviderTicketParamsAPI",
  r"/api/admin/providers","AdminProvidersAPI",
  r"/api/admin/providers/([\w\-]+)/delete","AdminProviderDeleteAPI", 
  r"/api/admin/providers/([\w\-]+)/users","AdminProviderUsersAPI", 
  r"/api/admin/providers/([\w\-]+)/users/(\d+)/delete","AdminProviderUsersDeleteAPI", 
  r"/api/admin/providers/([\w\-]+)/services","AdminProviderServicesAPI", 
  r"/api/admin/providers/([\w\-]+)/services/([a-f0-9]+)/delete","AdminProviderServicesDeleteAPI", 
  r"/api/admin/tickets/purge/(completed|all)","AdminPurgeTicketsAPI", 
  r"/api/admin/tickets","AdminTicketsAPI", 
  r"/blobs/([a-f0-9]{8})", "DirectDownloadAPI",
  r"/blobs/([a-f0-9]{32})", "DirectDownloadAPI",
  r"/static/(.*)", "StaticFileAPI",
  )

# Create the web app
app = web.application(urls, globals())

# Connect to the database. SQLite path defaults to a file under datastore/ so
# it lives alongside the uploaded-file tree, but can be overridden (e.g. by the
# test harness, which points this at a temp file per test run). Connection
# setup, PRAGMAs, and auto-initializing the schema from the bundled
# sql/init_db_sqlite.sql if the database is missing/empty all live in
# itksnap_dss_server.db -- see that module for details.
from itksnap_dss_server import db as _db
from itksnap_dss_server import __version__
sqlite_path = pargs.sqlite_path
db = _db.connect(sqlite_path)

# Root directory for uploaded/generated files (ticket inputs/results, attachments,
# service git checkouts). Configurable so test runs can point it at an isolated
# temp directory instead of colliding on a shared ./datastore.
datastore_root = pargs.datastore_root

# Configure the session. By default, the session is initialized with nothing
# but in no-auth mode, the session should be initialized as logged in with
# user set
if not pargs.noauth:

  # Blank session
  sess = web.session.Session(
    app, _db.SessionStore(db, 'sessions'),
    initializer={'loggedin': False, 'acceptterms': False, 'is_admin': False})

else:
  # Make sure user exists, if not populate in the user table
  new_token=os.urandom(24).hex()
  db.query(
    "insert into users (email,passwd,dispname,sysadmin,tier) "
    "  values('test@example.com',$new_token,'Test User', 1, 'poweruser') "
    "  on conflict (email) do nothing", vars=locals())

  # Get the user id of the test user
  user_id = db.select('users', where="email='test@example.com'")[0].id;

  # Prepopulated session
  sess = web.session.Session(
    app, _db.SessionStore(db, 'sessions'), 
    initializer={'loggedin': True, 'acceptterms': True, 'is_admin': True,
                 'email' : 'test@example.com', 'user_id' : user_id})




# Configure the template renderer with session support. Templates are
# bundled package data (itksnap_dss_server/templates/), resolved via
# importlib.resources rather than a path relative to the process's CWD --
# CWD-relative resolution here previously caused a real bug (templates
# failed to load when the process wasn't started from this exact directory).
_templates_dir = str(importlib.resources.files('itksnap_dss_server') / 'templates')
render = web.template.render(
  _templates_dir,
  globals={'markdown': markdown.markdown, 'session': sess,
           'version': __version__},
  cache=False);

# Configure the markdown to HTML converter (do we need this really? Why not HTML5?)
md = markdown.Markdown(output_format='html4',
    extensions = ['markdown.extensions.meta',
                  'markdown.extensions.tables'])

# A function to render a markdown template with parameters
def render_markdown(page, *args):
  # Render the page requested into a string
  text = getattr(render, page)(*args);

  # A context dict for menu rendering
  ctx = {}
  ctx['admin'] = web.ctx.path.startswith('/admin')
  ctx['path'] = web.ctx.path

  # Render the full page
  return render.style(md.convert(str(text)), ctx);

# Render markdown page without menus
def render_markdown_nomenus(page, *args):
  # Render the page requested into a string
  text = getattr(render, page)(*args);

  # A context dict for menu rendering
  ctx = {}
  ctx['admin'] = web.ctx.path.startswith('/admin')
  ctx['path'] = web.ctx.path

  # Render the full page
  return render.bare(md.convert(str(text)), ctx);

# Determine mime type from filename or return octet stream
def guess_mimetype(filename):
  if mimetypes.inited is False:
    mimetypes.init()
  mime_type = mimetypes.guess_type(filename)[0]
  if mime_type is None:
    mime_type="application/octet-stream"
  return mime_type

# This class facilitates working with the Google OAuth2 API
class OAuthHelper:

  def __init__(self):

    if not pargs.google_clientsecret:
      raise web.HTTPError("500 internal server error", {},
        "Google login is not configured: pass --google-clientsecret <path to client_secret.json> "
        "(or set ALFABIS_GOOGLE_CLIENTSECRET). Use --noauth for local dev/testing without it.")

    self.flow = client.flow_from_clientsecrets(
        pargs.google_clientsecret,
        scope=[
            'https://www.googleapis.com/auth/userinfo.email',
            'https://www.googleapis.com/auth/userinfo.profile'],
        redirect_uri=web.ctx.home+"/api/oauth2cb")

  def auth_url(self):
    return self.flow.step1_get_authorize_url()

  def authorize(self, auth_code):

    # Obtain credentials from the auth code
    self.credentials = self.flow.step2_exchange(auth_code)

    # Get use information from Google
    self.http_auth = self.credentials.authorize(httplib2.Http())
    user_info_service = build('oauth2','v2',http=self.http_auth)
    user_info = user_info_service.userinfo().get().execute()

    return user_info

# Single function to check whether the user is logged in
def is_logged_in():
  return sess.loggedin

def is_logged_in_as_admin():
  return sess.loggedin and sess.is_admin

# Print session contents 
def print_session():
  print("*** Session Info ***")
  print("  sess.loggedin = %d" % sess.loggedin)
  print("  sess.is_admin = %d" % sess.is_admin)
  print("  sess.email = %s" % sess.email)
  print("  sess.acceptterms= %d" % sess.acceptterms)

# Home Page handler
class index:
  def GET(self):

    # Create the URL for authorization
    auth_url=None
    if is_logged_in() == False:
      auth_url = OAuthHelper().auth_url()

    # The redirect URL for after authentication
    sess.return_uri=web.ctx.home
    return render_markdown("hohum", False, None, auth_url)

# Handler for accepting terms of service
class AcceptTermsRequest:
  def POST(self):
    if 'cb' in web.input() and web.input().cb == 'on':
      sess.acceptterms = True
      raise web.seeother("/token")
    else:
      sess.acceptterms = False
      raise web.seeother("/logout")

# Token request handler
class TokenRequest:

  def GET(self):

    # Create the URL for authorization
    auth_url=None
    token=None
    if is_logged_in() == False:
      auth_url = OAuthHelper().auth_url()
    else:
      email = sess.email
      res = db.select('users', where="email=$email", vars=locals())
      token=res[0].passwd

    # Get the user to accept the terms of service
    sess.return_uri=web.ctx.home + "/token"
    return render_markdown("token", auth_url, token)


# API-based token request: only works if you are already logged in
class TokenAPI:

  def GET(self):

    # Must be logged in and accepted terms, otherwise you have to use the web page
    if is_logged_in() is False or sess.acceptterms is False:
      raise web.HTTPError("401 unauthorized", {}, "Unauthorized access")

    # Retrieve the token
    email = sess.email
    res = db.select('users', where="email=$email", vars=locals())
    token=res[0].passwd

    # Return token
    return token

class LogoutPage:

  def GET(self):
    sess.kill()
    raise web.seeother('/')

class ServicesPage:

  def GET(self):
    
    # We must be logged in, but not much else
    if is_logged_in() is not True:
      raise web.seeother("/")

    web.header('Cache-Control','no-cache, no-store, must-revalidate')
    web.header('Pragma','no-cache')
    web.header('Expires', 0)

    # Get a listing of services with details
    services = db.query(
      "select name, shortdesc, githash, json, (strftime('%s','now') - pingtime) as since, "
      "       D.avg_runtime as avg_runtime, n_success, n_failed, "
      "       max(0,coalesce(W.count,0)) as queue_length "
      "from services S "
      "     left join ( "
      "         select service_githash, avg(runtime) as avg_runtime "
      "         from success_ticket_duration "
      "         where strftime('%s','now') - endtime < 86400 "
      "         group by service_githash "
      "     ) D on S.githash = D.service_githash "
      "     left join ( "
      "         select service_githash, "
      "                max(0,sum(TH.status = 'success')) as n_success, "
      "                max(0,sum(TH.status in ( 'failed', 'timeout'))) as n_failed "
      "         from ticket_history TH, tickets T "
      "         where TH.ticket_id = T.id  and strftime('%s','now') - atime < 86400 "
      "         group by service_githash "
      "     ) Q on Q.service_githash = githash "
      "     left join ( "
      "         select service_githash, count(id) as count "
      "         from tickets where status='ready' group by service_githash "
      "     ) W on W.service_githash = githash "
      "where S.current = 1 "
      "order by n_success desc");

    # Parse through the results into something more readable
    serv_data = []
    for x in services:
      s = {}
      j = json.loads(x.json)
      s['name'] = x.name
      s['shortdesc'] = x.shortdesc;
      # Older services' service.json may lack these optional fields
      s['longdesc'] = j.get('longdesc', '')
      s['url'] = j.get('url')
      alive_sec = x.since;
      s['alive_btn'] = 'green' if alive_sec < 600 else ('yellow' if alive_sec < 3600 else 'red')
      s['alive_min'] = round(alive_sec / 60,2)

      n_s = x.n_success if x.n_success is not None else 0
      n_f = x.n_failed if x.n_failed is not None else 0

      if n_s + n_f == 0:
        s['srate_btn'] = "cyan"
        s['srate_tooltip'] = "No tickets completed in the last 24 hours"
      else:
        err_rate = n_f * 1.0 / (n_s + n_f)
        s['srate_btn'] = "green" if err_rate < 0.1 else ("yellow" if err_rate < 0.2 else "red")
        s['srate_tooltip'] = "Success: %d, Failed: %d, Error Rate: %f" % (n_s, n_f, err_rate)

      ql = x.queue_length
      s['queuelen_btn'] = "cyan" if ql == 0 else ("green" if ql < 5 else ("yellow" if ql < 25 else "red"))
      s['queuelen'] = x.queue_length

      if x.avg_runtime is not None:
        s['runtime'] = "<br>%4.1f min" % (x.avg_runtime / 60.0)
      else:
        s['runtime'] = ""

      serv_data.append(s)

    return render_markdown("services_home", serv_data)



class AdminPage:

  def GET(self):
    
    # We must be logged in, but not much else
    if is_logged_in_as_admin() is not True:
      raise web.HTTPError("401 unauthorized", {}, "Unauthorized access")

    return render_markdown("admin")


class AdminTicketsPage:

  # ts is an epoch-seconds int (as stored in the ticket_history.atime column)
  def format_date(self, ts):

    if ts is None:
      return None

    dt = datetime.datetime.fromtimestamp(ts)
    n = datetime.datetime.now()
    if n.year == dt.year:
      if n.day == dt.day:
        return dt.strftime("%H:%M");
      return dt.strftime("%b %d  %H:%M");
    return dt.strftime("%b %d %Y  %H:%M");

  # t1, t2 are epoch-seconds ints
  def format_delta(self, t1, t2):

    if t1 is None or t2 is None:
      return None

    seconds = int(t2 - t1)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)

    if h > 0:
      return "%02d:%02d:%02d" % (h,m,s)
    else:
      return "%02d:%02d" % (m,s)


  def GET(self):

    # We must be logged in, but not much else
    if is_logged_in_as_admin() is not True:
      raise web.HTTPError("401 unauthorized", {}, "Unauthorized access")

    # Get the listing of tickets, this is a hell of a query
    q = db.query(
        "select T.id, S.name, T.status, email, dispname, "
        "       tinit, tclaimed, tsuccess, tfailed, ttimeout, tdeleted, progress "
        "from tickets T "
        "     left join users U on T.user_id = U.id "
        "     left join services S on T.service_githash = S.githash "
        "     left join (select ticket_id, "
        "                       max(case when status='init' then atime else NULL end) as tinit, "
        "                       max(case when status='claimed' then atime else NULL end) as tclaimed, "
        "                       max(case when status='success' then atime else NULL end) as tsuccess, "
        "                       max(case when status='failed' then atime else NULL end) as tfailed, "
        "                       max(case when status='timeout' then atime else NULL end) as ttimeout, "
        "                       max(case when status='deleted' then atime else NULL end) as tdeleted "
        "                from ticket_history group by ticket_id) TH on TH.ticket_id = T.id "
        "     left join (select ticket_id, sum(progress * (chunk_end - chunk_start)) as progress "
        "                from ticket_progress group by ticket_id) P on P.ticket_id = T.id "
        "order by T.id desc limit 100")

    # Send this query to the web page
    tix_data=[]
    for row in q:
      
      # Orgaize the data for this ticket
      T = {}
      print(row)
      T['id'] = row.id
      T['service'] = row.name
      T['status'] = row.status

      # If the status is 'deleted', show the last useful status
      if row.status == 'deleted':
        T['deleted'] = True
        T['status'] = 'failed' if row.tfailed is not None else (
          'timeout' if row.ttimeout is not None else (
            'success' if row.tsuccess is not None else 'aborted'))
      else:
        T['deleted'] = False
        T['status'] = row.status
                          
      T['status_color'] = 'darkred' if T['status'] in ('failed','timeout') else (
        'darkgreen' if T['status'] == 'success' else (
          'goldenrod' if T['status'] == 'aborted' else 'gray'))
                          
      T['email'] = row.email
      T['dispname'] = row.dispname
      if len(T['dispname']) == 0:
        T['dispname'] = T['email']
      
      T['T_init'] = self.format_date(row.tinit)
      T['T_claim'] = self.format_delta(row.tinit, row.tclaimed)

      # Figure out the end date
      t_end = int(time.time());
      for t_test in (row.tsuccess, row.tfailed, row.ttimeout, row.tdeleted):
        if t_test is not None and t_test < t_end:
          t_end = t_test

      T['T_end'] = self.format_delta(row.tclaimed, t_end)
      T['progress'] = row.progress
      


      tix_data.append(T)

    return render_markdown("admin_tickets", tix_data)


class AdminTicketsDetailPage:

  def GET(self, ticket_id):

    # We must be logged in, but not much else
    if is_logged_in_as_admin() is not True:
      raise web.HTTPError("401 unauthorized", {}, "Unauthorized access")

    # Get the detail using the API
    qr = TicketLogic(ticket_id).get_detail()

    # Get formatted JSON
    ticket_json = json.dumps(qr, default=my_json_converter, indent=4)

    # Render the page
    return render_markdown_nomenus("admin_ticket_detail", ticket_id, ticket_json)


class AdminServicesPage:

  def GET(self):

    # We must be logged in, but not much else
    if is_logged_in_as_admin() is not True:
      raise web.HTTPError("401 unauthorized", {}, "Unauthorized access")

    # Query the list of providers
    r_prov = db.select('providers', where='current is true', vars=locals())

    # Create a dictionary of providers
    pd = {}

    # Go through query filling out provider info
    for row_prov in r_prov:

      # The name of the current provider
      p_id = row_prov.name
      
      # Dictionary for this provider
      pd[p_id] = {}

      # Query the list of services for this provider
      r_serv = db.query(
        "select A.name, A.version, A.githash from services A, provider_services B "
        "where A.githash = B.service_githash and B.current is TRUE and A.current is TRUE "
        "      and B.provider_name = $p_id "
        "order by A.name, A.version", vars = locals())

      pd[p_id]['services'] = query_as_array_of_dict(r_serv, ['name','version','githash'])

      # Query the list of users for this provider
      r_users = db.query(
        "select email,id,dispname,admin from users A, provider_access B "
        "where A.id = B.user_id and B.provider=$p_id "
        "order by email", vars=locals())

      pd[p_id]['users'] = query_as_array_of_dict(r_users, ['email', 'id', 'dispname', 'admin'])

    return render_markdown("admin_services", pd)






class AboutPage:

  def GET(self):
    
    return render_markdown("about")

# ======================
# Business Logic classes
# ======================

# Logic around tickets. This class is initialized around the ticket ID
class TicketLogic:

  def __init__(self, ticket_id):
    self.ticket_id = ticket_id

  # NOTE: web.py's SqliteResultSet (unlike its Postgres ResultSet) does not
  # support len() at all -- it only supports bool()/iteration/indexing, since
  # sqlite3's cursor.rowcount is not reliable for SELECTs. So query-result
  # emptiness checks throughout this file use bool(res)/`not res`/`if res:`
  # rather than len(res), and counts materialize to a list first.
  def check_consumer_access(self, user_id, status_list = None):
    res = db.select("tickets",where="user_id=$user_id and id=$self.ticket_id",vars=locals())
    return bool(res) and (status_list is None or res[0].status in status_list)

  def check_provider_access(self, provider_id, status_list = None):
    res = db.query(
      "select T.id, T.status from tickets T, provider_access PA, provider_services PS "
      "where T.id = $self.ticket_id and PA.user_id = $provider_id "
      "  and T.service_githash = PS.service_githash and PA.provider = PS.provider_name",
      vars=locals())
    return bool(res) and (status_list is None or res[0].status in status_list)

  def is_not_deleted(self):
    res = db.select("tickets",where="id=$self.ticket_id", vars=locals())
    return bool(res) and (res[0].status != 'deleted')

  # Check that the specified provider holds the ticket's most recent claim, that the
  # claim has not expired, and that it was made for the ticket's current stage. A
  # provider whose temporary claim lapsed (or whose ticket was then claimed by someone
  # else), or that moved the ticket on to the next stage, no longer has access.
  def check_provider_claimed(self, user_id):
    now = int(time.time())
    res = db.query(
      "select id from claim_history "
      "where id = (select max(id) from claim_history where ticket_id = $self.ticket_id) "
      "  and puser_id = $user_id "
      "  and (expires is null or expires > $now) "
      "  and stage is (select stage from tickets where id = $self.ticket_id)",
      vars=locals());
    return bool(res)

  # Set the status of the ticket. This sets the status in the 'tickets' table but
  # also logs the status change in the 'ticket_history' table
  def set_status(self, new_status):

    with db.transaction():

      # Set the status of the ticket in the database
      db.update("tickets", where="id = $self.ticket_id", status = new_status, vars=locals())

      # Insert the history entry
      db.insert("ticket_history", ticket_id = self.ticket_id, status = new_status);

      # Return the new status
      return db.select("tickets", where="id=$self.ticket_id", vars=locals())[0].status;

  # The ticket's current stage (None for a single-stage service)
  def get_stage(self):
    return db.select("tickets", what="stage", where="id=$self.ticket_id", vars=locals())[0].stage

  # The StageSpec of this ticket's service
  def get_stage_spec(self):
    githash = db.select('tickets', what='service_githash', where='id=$self.ticket_id',
                        vars=locals())[0].service_githash
    return StageSpec.for_service(githash)

  # Put the ticket in the first stage of its service and in the 'ready' state. Used
  # when the consumer submits the ticket and when it is retried.
  def queue_first_stage(self):
    first = self.get_stage_spec().first()
    with db.transaction():
      db.update("tickets", where="id = $self.ticket_id", stage=first, vars=locals())
      return self.set_status("ready")

  # Called by the provider that finished the current stage: moves the current
  # results to stages/<stage>, where providers of later stages can read them, puts
  # the ticket in the next stage and returns it to 'ready'. Raises ValueError if
  # there is no next stage.
  def advance_stage(self):
    stage = self.get_stage()
    next_stage = self.get_stage_spec().next(stage)
    if next_stage is None:
      raise ValueError("Ticket %s is in its last stage" % self.ticket_id)

    with db.transaction():
      db.update("tickets", where="id = $self.ticket_id", stage=next_stage, vars=locals())
      db.delete("ticket_progress", where="ticket_id=$self.ticket_id", vars=locals())
      new_status = self.set_status("ready")

      stage_dir = self.get_filedir("stages/%s" % stage)
      shutil.rmtree(stage_dir)
      results_dir = self.get_filedir("results")
      shutil.move(results_dir, stage_dir)

      self.append_log("info", "Stage %s completed, ticket queued for stage %s" % (stage, next_stage))
      return new_status


  # Add a message to the ticket log
  def append_log(self, category, message):

    log_id = None

    # This requires a transaction
    with db.transaction():

      # Create a log entry for this ticket
      log_id = db.insert("ticket_log",
        ticket_id=self.ticket_id, category=category, message=message)

      # Assign all unfiled attachments to this log message
      db.query(
        "insert into ticket_log_attachment "
        "  select $log_id,A.id from ticket_attachment as A "
        "    left join ticket_log_attachment as B on A.id = B.attachment_id "
        "    where ticket_id = $self.ticket_id and B.log_id is null",
        vars=locals())

    # Find all the unassigned attachments for this ticket
    return log_id

  # Query logs - returns a database result
  def get_logs(self, start_id):

    return db.query(
        "select L.*,count(B.attachment_id) as attachments "
        "  from ticket_log L left join ticket_log_attachment B on L.id = B.log_id "
        "  where ticket_id = $self.ticket_id and id > $start_id group by L.id,log_id"
        "  order by atime",
        vars=locals());

  # Measure the total progress for a ticket. Providers report progress from 0 to 1
  # within the current stage; for a multi-stage service, stage k of n maps to the
  # range [k/n, (k+1)/n] of the total.
  def total_progress(self):
    res = db.query(
      "select max(0, coalesce(sum((chunk_end-chunk_start) * progress), 0)) as x from ticket_progress "
      "where ticket_id=$self.ticket_id",
      vars=locals())
    x = float(res[0].x) if res else 0.0
    (k, n) = self.get_stage_spec().position(self.get_stage())
    return (k + x) / n

  # Measure the total progress for a ticket
  def queue_position(self):
    res = db.query(
      "select count(id) as x from tickets "
      "where service_githash = (select service_githash from tickets where id = $self.ticket_id) "
      "  and status='ready' "
      "  and id <= $self.ticket_id",
      vars=locals())
    if res:
      return res[0].x

  # Update the progress of a ticket for a chunk
  def set_chunk_progress(self, chunk_start, chunk_end, progress):
    with db.transaction():

      # Update the ping on this service
      db.query(
        "update services set pingtime=(strftime('%s','now')) "
        "where githash = (select service_githash from tickets where id = $self.ticket_id)",
        vars=locals());

      # If progress value inside of the chunk is zero, this triggers an update where all values
      # inside of the chunk are deleted, and no further action is taken
      if float(progress) == 0.0:

        nd = db.delete("ticket_progress",
	  where="ticket_id = $self.ticket_id and chunk_start >= $chunk_start and chunk_end <= $chunk_end",
	  vars=locals())

      else:

        # Try to update the progress line
        n = db.update("ticket_progress", 
          where="ticket_id = $self.ticket_id and chunk_start=$chunk_start and chunk_end=$chunk_end", 
          progress = progress, vars=locals())

        # If nothing got updated, this means we need to insert
        if n == 0:
          db.insert("ticket_progress", 
            ticket_id=self.ticket_id, chunk_start=chunk_start,
            chunk_end=chunk_end, progress=progress)

  # Get the file directory for given area
  def get_filedir(self, area):
    filedir = '%s/tickets/%08d/%s' % (datastore_root, int(self.ticket_id), area)
    if not os.path.exists(filedir):
      os.makedirs(filedir)
    return filedir

  # List all the files associated with ticket in a given area
  def list_files(self, area):

    # List all of the files
    filedir = self.get_filedir(area)

    # Send the directory contents as CSV
    return directory_as_csv(filedir)

  # Erase the ticket file directory
  def erase_dir(self, area):
    filedir = '%s/tickets/%08d/%s' % (datastore_root, int(self.ticket_id), area)
    if os.path.exists(filedir):
      shutil.rmtree(filedir)

  # Erase the attachments for a ticket
  def erase_attachments(self):
    filedir = '%s/attachments/%08d' % (datastore_root, int(self.ticket_id))
    if os.path.exists(filedir):
      shutil.rmtree(filedir)

  # Receive uploaded files associated with a ticket and area
  def receive_file(self, area, fileobj):

    # Get the directory to store this in
    filedir = self.get_filedir(area)
    filepath=fileobj.filename.replace('\\','/') # replaces the windows-style slashes with linux ones.
    filename=filepath.split('/')[-1] # splits the and chooses the last part (the filename with extension)
    
    with open(filedir +'/'+ filename,'wb') as fout: # creates the file where the uploaded file should be stored
      shutil.copyfileobj(fileobj.file, fout) # streams the uploaded file to the newly created file.

    # Return the local path to file
    return filename

  # Serve file from given area
  def get_nth_file(self, area, file_index):

    # Get the ticket directory
    filedir = self.get_filedir(area)

    # Get the specified file
    filename = get_indexed_file(filedir, int(file_index))
    if filename is None:
      return self.raise_badrequest("File %s does not exist for ticket %d" % file_index,self.ticket_id)

    return filename

  # Delete the ticket
  def delete_ticket(self):

    # Mark the ticket as having been deleted
    new_status = self.set_status("deleted")

    # Empty the directory for this ticket (in case it exists from a previous DB)
    for area in ('input','results','stages'):
      self.erase_dir(area)

    # Clear the attachments
    self.erase_attachments()

    return new_status

  # Retry ticket
  def retry(self):

    # Mark the ticket as being ready again, in the first stage
    new_status = self.queue_first_stage()

    # Empty the results of all stages
    self.erase_dir("results")
    self.erase_dir("stages")

    # Make a log entry
    self.append_log("info", "Retrying ticket")

    # Return the new status
    return new_status

  # Create an attachment entry in the database and get ready to upload attachment
  def add_attachment(self, desc, filename, mime_type = None):

    # Create a new hash for the attachment
    ahash = uuid.uuid4().hex

    # Check for mime type
    if mime_type is None:
      mime_type = guess_mimetype(filename)

    # Insert the entry into log_attachment
    res = db.insert("ticket_attachment", ticket_id=self.ticket_id, 
        description=desc, mime_type=mime_type, uuid = ahash)

    # Create the directory for the attachment
    filedir = '%s/attachments/%08d' % (datastore_root, int(self.ticket_id))
    if not os.path.exists(filedir):
      os.makedirs(filedir)

    # Create the new filename based on the hash
    filebase = basename(filename)
    fullext = filebase[filebase.find('.'):]
    newname = ahash + fullext;

    # Create the filename where this attachment will be stored
    afile = filedir +'/'+ newname

    # Return a tuple of dbindex, hash, and filename
    return (res, ahash, afile)

  # Get the job parameters stored for this ticket (a dict, empty if none are set)
  def get_params(self):
    res = db.select('tickets', what='params', where='id=$self.ticket_id', vars=locals())
    params = res[0].params if res else None
    return json.loads(params) if params else {}

  # Store the job parameters for this ticket (a dict)
  def set_params(self, params):
    params_json = json.dumps(params)
    db.update('tickets', where='id=$self.ticket_id', params=params_json, vars=locals())

  # Get the ParameterSpec of this ticket's service
  def get_param_spec(self):
    githash = db.select('tickets', what='service_githash', where='id=$self.ticket_id',
                        vars=locals())[0].service_githash
    return ParameterSpec.for_service(githash)

  # Get ticket detail in a JSON-dumpable structure
  def get_detail(self):

    # Initialize the query result
    qr = {}

    # Get the status of this ticket
    qr['status'] = db.select('tickets', where='id=$self.ticket_id', vars=locals())[0].status;

    # Current stage (null for a single-stage service)
    qr['stage'] = self.get_stage()

    # Job parameters
    qr['params'] = self.get_params()

    # Depending on status, assign progress
    if qr['status'] == 'claimed':
      qr['progress'] = float(TicketLogic(self.ticket_id).total_progress())
    elif qr['status'] in ('failed','success','timeout'):
      qr['progress'] = 1.0
    else:
      qr['progress'] = 0.0

    # If the status is 'ready', report the queue position (global)
    if qr['status'] == 'ready':
      qresult = db.query(
        "select count(*) as count from tickets where status='ready' and id <= $self.ticket_id",
        vars=locals())
      qr['queue_position'] = qresult[0].count

    # User can request partial update since given log_id
    start_id=0
    if "since" in web.input():
      start_id=web.input().since

    # Get the logs for this ticket
    qresult = TicketLogic(self.ticket_id).get_logs(start_id)

    # Convert this query to an array
    logs = query_as_array_of_dict(qresult, ['id','atime','category','attachments','message'])

    # For each entry in the log array, get its attachments
    for log_entry in logs:
      if log_entry['attachments'] > 0:
        qresult = TicketLogLogic(log_entry['id']).get_attachments()
        log_entry['attachments'] = query_as_array_of_dict(qresult, ['id','description','mime_type','url'])
      else:
        log_entry['attachments'] = []

    # Store the logs
    qr['log'] = logs

    return qr


# Logic around ticket log messages. 
class TicketLogLogic:

  def __init__(self, log_id):
    self.log_id = log_id

  def check_provider_access(self, provider_id, state_list = None):
    # Get the ticket id
    res = db.select('ticket_log',where="id=$self.log_id")
    if len(res) != 1:
      raise_badrequest('Invalid log id')
    
    # Check access to the the ticket
    TicketLogic(res[0].ticket_id).check_provider_access(provider_id)

    # Check the states
    return (state_list is None or res[0].state in state_list)

  def check_consumer_access(self, user_id):

    res = db.query(
      "select L.id from ticket_log L, tickets T "
      "where T.user_id = $user_id and T.id = L.ticket_id and L.id = $self.log_id",
      vars=locals())

    return bool(res)

  # List all attachments for this log entry with URLs
  def get_attachments(self):

    urlbase = web.ctx.home + '/blobs/'
    return db.query(
      "select id,description,mime_type,$urlbase || substr(uuid,0,9) as url "
      "  from ticket_attachment A left join ticket_log_attachment B "
      "    on A.id = B.attachment_id "
      "  where B.log_id = $self.log_id order by id",
      vars=locals());

  # Create an attachment entry in the database and get ready to upload attachment
  def add_attachment(self, desc, filename, mime_type = None):

    # Create a new hash for the attachment
    ahash = uuid.uuid4().hex

    # Check for mime type
    if mime_type is None:
      mime_type = guess_mimetype(filename)

    # Create a database entry
    with db.transaction():
      
      # Insert the entry into log_attachment
      res = db.insert("ticket_log_attachment", log_id=self.log_id, 
        description=desc, mime_type=mime_type, uuid = ahash)

      # Get the number of attachments
      res2 = db.query(
        "select count(id) from ticket_log_attachment "
        "where log_id = $self.log_id", vars=locals())

      # Update the attachment count
      db.update("ticket_log", where="id = $self.log_id", attachments=res2[0].count, vars=locals())

    # Create the directory for the output
    filedir = '%s/logdata/%08d' % (datastore_root, int(self.log_id))
    if not os.path.exists(filedir):
      os.makedirs(filedir)

    # Create the new filename based on the hash
    filebase = basename(filename)
    fullext = filebase[filebase.find('.'):]
    newname = ahash + fullext;

    # Create the filename where this attachment will be stored
    afile = filedir +'/'+ newname

    # Return a tuple of dbindex, hash, and filename
    return (res, ahash, afile)

  # Change the status of the log entry
  def set_status(self, status):

    return db.update("ticket_log", where="id = $self.log_id", state = status, vars=locals())

# Logic around providers and services (which providers offer which service, etc)
class ProviderServiceLogic:

  # Check for any services that do not have a provider and mark them not current
  def clean_orphaned_services(self):
    
    # Get a list of service githashshes and whether the service has any providers
    q = db.query(
      "select S.githash, max(PS.current) as any_prov "
      "from provider_services PS, services S "
      "where S.githash=PS.service_githash "
      "GROUP BY S.githash", vars=locals())

    # For each service that has been 'orphaned', disable it
    for qrow in q:
      if not qrow.any_prov:
        db.update("services", where="githash=$qrow.githash", current=False, vars=locals())


# Logic around claiming tickets and scheduling
# SQL condition on the 'tickets' table matching any of the given (githash, stage)
# pairs; a stage of None matches every stage of that service
def service_stage_filter(service_stage_list):
  clauses = []
  for (githash, stage) in service_stage_list:
    if stage is None:
      clauses.append(web.reparam("service_githash = $githash", locals()))
    else:
      clauses.append(web.reparam("(service_githash = $githash and stage = $stage)", locals()))
  return web.SQLQuery("(") + web.SQLQuery.join(clauses, " or ") + web.SQLQuery(") ")


class ClaimLogic:

  def __init__(self, user_id, provider_name, provider_code):
    (self.user_id, self.provider_name, self.provider_code) = (user_id, provider_name, provider_code)

  # Return to 'ready' every claimed ticket whose most recent claim is temporary
  # and has expired. Expiration is applied lazily: this is called before any
  # operation that claims tickets or reports on the ready queue to providers.
  @staticmethod
  def release_expired_claims():
    now = int(time.time())
    with db.transaction():
      # A single UPDATE...RETURNING so that concurrent callers cannot both
      # release (and log) the same ticket
      res = list(db.query(
        "update tickets set status = 'ready' "
        "where status = 'claimed' and id in ( "
        "  select C.ticket_id from claim_history C "
        "  where C.expires is not null and C.expires <= $now "
        "    and C.id = (select max(id) from claim_history where ticket_id = C.ticket_id)) "
        "returning id", vars=locals()))

      for row in res:
        ticket_id = row.id
        tl = TicketLogic(ticket_id)
        db.insert("ticket_history", ticket_id=ticket_id, status="ready")
        db.delete("ticket_progress", where="ticket_id=$ticket_id", vars=locals())
        tl.erase_dir("results")
        tl.append_log("info", "Temporary claim expired, ticket returned to the queue")

      return [row.id for row in res]

  # Create a claim_history entry for a newly claimed ticket and log it
  @staticmethod
  def record_claim(ticket_id, user_id, provider_name, provider_code, timeout):
    expires = int(time.time()) + timeout if timeout is not None else None
    stage = TicketLogic(ticket_id).get_stage()
    db.insert("claim_history",
              ticket_id=ticket_id,
              provider=provider_name,
              provider_code=provider_code,
              puser_id=user_id,
              expires=expires,
              stage=stage)

    tl = TicketLogic(ticket_id)
    tl.set_status("claimed")
    if timeout is None:
      tl.append_log("info", "Ticket claimed by provider %s instance %s"
                    % (provider_name, provider_code))
    else:
      tl.append_log("info", "Ticket temporarily claimed by provider %s instance %s for %d seconds"
                    % (provider_name, provider_code, timeout))

  # Claim a specific ticket, e.g., when a job queued under a temporary claim starts
  # working on it. With timeout=None the claim becomes permanent (the ticket is
  # being worked on); otherwise it expires timeout seconds from now. Succeeds if:
  #   - the ticket's latest claim is a live temporary claim held by this provider
  #     instance (same user, provider and provider code): the claim is renewed;
  #   - or the ticket is 'ready' (e.g., the temporary claim lapsed and nobody else
  #     took it): the ticket is claimed anew.
  # Fails if the ticket is permanently claimed (by anyone, including this caller,
  # so that only one job can start working on a ticket), temporarily claimed by
  # another provider instance, or in any other state. It also fails if this provider
  # instance claimed the ticket before, in a different stage than the ticket is in
  # now: the job was queued for a stage that someone else has since completed.
  # Returns True on success.
  def renew_claim(self, ticket_id, timeout):
    with db.transaction():
      ClaimLogic.release_expired_claims()

      now = int(time.time())
      expires = now + timeout if timeout is not None else None
      (user_id, provider_name, provider_code) = (self.user_id, self.provider_name, self.provider_code)

      # Renew this instance's live temporary claim
      res = db.query(
        "update claim_history set expires = $expires "
        "where id = (select max(id) from claim_history where ticket_id = $ticket_id) "
        "  and puser_id = $user_id and provider = $provider_name "
        "  and provider_code = $provider_code "
        "  and expires is not null and expires > $now "
        "  and exists (select 1 from tickets where id = $ticket_id and status = 'claimed') "
        "returning id", vars=locals())
      if res:
        if timeout is None:
          TicketLogic(ticket_id).append_log("info", "Ticket claimed by provider %s instance %s"
                                            % (provider_name, provider_code))
        else:
          TicketLogic(ticket_id).append_log("info",
              "Temporary claim by provider %s instance %s extended for %d seconds"
              % (provider_name, provider_code, timeout))
        return True

      # Otherwise, claim the ticket if it is back in the queue. As with the other
      # claims, a single atomic UPDATE...RETURNING so that only one caller wins.
      res = db.query(
        "update tickets set status = 'claimed' "
        "where id = $ticket_id and status = 'ready' "
        "  and not exists (select 1 from claim_history C "
        "    where C.id = (select max(id) from claim_history "
        "                  where ticket_id = $ticket_id and puser_id = $user_id "
        "                    and provider = $provider_name and provider_code = $provider_code) "
        "      and C.stage is not tickets.stage) "
        "returning id", vars=locals())
      if res:
        ClaimLogic.record_claim(ticket_id, user_id, provider_name, provider_code, timeout)
        return True

      return False

  # Claim the highest-priority 'ready' ticket among the given services. The list
  # holds (githash, stage) pairs, where stage None matches every stage (see
  # ProviderAPIBase.get_service_stage_list).
  def claim_multiservice(self, service_stage_list, timeout=None):

    svc_filter = service_stage_filter(service_stage_list)
    githash_list = [g for (g, stage) in service_stage_list]

    with db.transaction():

      # Update the ping on all services
      db.update("services", where="githash in $githash_list",
                pingtime=web.SQLLiteral("strftime('%s','now')"), vars=locals())

      # Return any tickets with lapsed temporary claims to the queue
      ClaimLogic.release_expired_claims()

      # Atomically claim the highest-priority 'ready' ticket for one of these services.
      # A single UPDATE...WHERE...RETURNING (rather than SELECT then UPDATE) avoids a
      # race between concurrent claim requests under SQLite.
      # TODO: we need some sort of a fair scheduling scheme. The current scheme is
      # pretty ridiculous
      res = db.query(
        web.SQLQuery("update tickets set status = 'claimed' "
                     "where id = (select id from tickets "
                     "            where status = 'ready' and ") + svc_filter +
        web.SQLQuery("            order by id asc limit 1) "
                     "  and status = 'ready' "
                     "returning id"))

      # Nothing returned? Means there are no ready tickets
      if not res:
        return None

      # Now we have a ticket
      ticket_id = res[0].id

      # Record the claim, mark the ticket as claimed and log it for the user
      ClaimLogic.record_claim(ticket_id, self.user_id, self.provider_name,
                              self.provider_code, timeout)

      # Return the ticket id and service hash
      return db.select("tickets", where="id=$ticket_id", vars=locals())


# Logic around services. This class is initialized with a service ID
class ServiceLogic:

  def __init__(self, service_githash):
    self.service_githash = service_githash

  def check_provider_access(self, user_id):
    res = db.query(
      "select * from provider_access PA, provider_services PS "
      "where PS.service_githash=$self.service_githash "
      "  and PS.provider_name = PA.provider"
      "  and user_id = $user_id",
      vars=locals());
    return bool(res)

  def claim_ticket(self, user_id, provider_name, provider_code, timeout=None, stage=None):

    # Create a transaction because this operation must be atomic
    with db.transaction():

      # Update the ping on this service
      db.query("update services set pingtime=(strftime('%s','now')) where githash = $self.service_githash", vars = locals());

      # Return any tickets with lapsed temporary claims to the queue
      ClaimLogic.release_expired_claims()

      # Atomically claim the highest-priority 'ready' ticket for this service. A single
      # UPDATE...WHERE...RETURNING (rather than SELECT then UPDATE) avoids a race between
      # concurrent claim requests under SQLite.
      # TODO: For now the priority is just based on the ticket serial number, but this
      # will need to be updated to use an actual prioritization system in the future
      res = db.query(
          "update tickets set status = 'claimed' "
          "where id = (select id from tickets "
          "            where service_githash = $self.service_githash and status = 'ready' "
          "              and ($stage is null or stage = $stage) "
          "            order by id asc limit 1) "
          "  and status = 'ready' "
          "returning id", vars=locals());

      # Nothing returned? Means there are no ready tickets
      if not res:
        return None

      # Now we have a ticket
      ticket_id = res[0].id

      # Record the claim, mark the ticket as claimed and log it for the user
      ClaimLogic.record_claim(ticket_id, user_id, provider_name, provider_code, timeout)

      # Return the ticket ID
      return ticket_id


# Job parameters declared by a service in the 'parameters' list of its service.json.
# Each entry has a 'name' and a 'type' (string, integer, number, boolean, choice) and
# optionally 'displayname', 'hint', 'default', 'required', 'min'/'max' (integer and
# number) and 'choices' (choice: a list of {name, displayname}). The constructor
# checks the declaration and raises ValueError with a readable message if it is bad.
class ParameterSpec:

  TYPES = ('string', 'integer', 'number', 'boolean', 'choice')
  TYPE_ALIASES = {'choose_one': 'choice'}
  NAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')

  def __init__(self, param_list):
    if param_list is None:
      param_list = []
    if not isinstance(param_list, list):
      raise ValueError("'parameters' must be a list")

    # Parameters by name, in declaration order
    self.params = {}
    for p in param_list:
      if not isinstance(p, dict):
        raise ValueError("each parameter must be an object")
      name = p.get('name')
      if not isinstance(name, str) or not self.NAME_RE.match(name):
        raise ValueError("invalid parameter name %r" % (name,))
      if name in self.params:
        raise ValueError("duplicate parameter name '%s'" % name)

      ptype = self.TYPE_ALIASES.get(p.get('type'), p.get('type'))
      if ptype not in self.TYPES:
        raise ValueError("parameter '%s' has unknown type %r" % (name, p.get('type')))
      p = dict(p, type=ptype)

      if ptype == 'choice':
        choices = p.get('choices')
        if not isinstance(choices, list) or not choices:
          raise ValueError("parameter '%s' must have a non-empty list of choices" % name)
        cnames = [c.get('name') if isinstance(c, dict) else None for c in choices]
        if not all(isinstance(c, str) and c for c in cnames) or len(set(cnames)) != len(cnames):
          raise ValueError("choices of parameter '%s' must have unique, non-empty names" % name)
        p['choice_names'] = cnames

      for bound in ('min', 'max'):
        if bound in p:
          if ptype not in ('integer', 'number'):
            raise ValueError("parameter '%s': '%s' only applies to integer and number" % (name, bound))
          if not self._is_number(p[bound]):
            raise ValueError("parameter '%s': '%s' must be a number" % (name, bound))
      if 'min' in p and 'max' in p and p['min'] > p['max']:
        raise ValueError("parameter '%s': min is greater than max" % name)

      if 'required' in p and not isinstance(p['required'], bool):
        raise ValueError("parameter '%s': 'required' must be true or false" % name)

      if 'default' in p:
        p['default'] = self._coerce(p, p['default'], "default of parameter '%s'" % name)

      self.params[name] = p

  @staticmethod
  def for_service(githash):
    res = list(db.select("services", what="json", where="githash=$githash", vars=locals()))
    if not res:
      raise ValueError("service %s not found" % githash)
    return ParameterSpec(json.loads(res[0].json).get('parameters'))

  @staticmethod
  def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

  # Convert a value supplied by a client (JSON value, or a string from a form post) to
  # the parameter's type. Raises ValueError if it does not fit.
  def _coerce(self, p, v, what=None):
    what = what or "parameter '%s'" % p['name']
    t = p['type']
    mismatch = ValueError("%s must be of type %s, got %r" % (what, t, v))
    if t == 'string' or t == 'choice':
      if not isinstance(v, str):
        raise mismatch
      if t == 'choice' and v not in p['choice_names']:
        raise ValueError("%s must be one of: %s" % (what, ", ".join(p['choice_names'])))
    elif t == 'boolean':
      if isinstance(v, str) and v.lower() in ('true', '1', 'yes', 'on'):
        v = True
      elif isinstance(v, str) and v.lower() in ('false', '0', 'no', 'off'):
        v = False
      elif not isinstance(v, bool):
        raise mismatch
    else:
      if isinstance(v, str):
        try:
          v = int(v) if t == 'integer' else float(v)
        except ValueError:
          raise mismatch
      if not self._is_number(v) or (t == 'integer' and isinstance(v, float) and not v.is_integer()):
        raise mismatch
      if t == 'integer':
        v = int(v)
      if 'min' in p and v < p['min']:
        raise ValueError("%s must be at least %s" % (what, p['min']))
      if 'max' in p and v > p['max']:
        raise ValueError("%s must be at most %s" % (what, p['max']))
    return v

  # Check the given values (a dict) and return a clean dict. With partial=True, only
  # the values supplied are checked (used when a consumer sets some of the values).
  # Otherwise, defaults are filled in and missing required values are an error.
  def validate(self, values, partial=False):
    for name in values:
      if name not in self.params:
        raise ValueError("unknown parameter '%s'" % name)
    out = {}
    for name, p in self.params.items():
      if name in values:
        out[name] = self._coerce(p, values[name])
      elif partial:
        continue
      elif 'default' in p:
        out[name] = p['default']
      elif p.get('required', True):
        raise ValueError("required parameter '%s' has not been set" % name)
    return out


# Processing stages declared by a service in the optional 'stages' list of its
# service.json, e.g. a GPU stage followed by a CPU stage that are handled by different
# providers. Each entry has a 'name' and optionally 'displayname' and 'hint'. Stages run
# in the order listed. A service without 'stages' has a single unnamed stage, and its
# tickets have a null stage.
class StageSpec:

  NAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_\-]*$')

  # Check the declaration (raises ValueError) and keep the list of stage names
  def __init__(self, stage_list):
    if stage_list is None:
      stage_list = []
    if not isinstance(stage_list, list):
      raise ValueError("'stages' must be a list")
    self.names = []
    for s in stage_list:
      name = s.get('name') if isinstance(s, dict) else None
      if not isinstance(name, str) or not self.NAME_RE.match(name):
        raise ValueError("invalid stage name %r" % (name,))
      if name in self.names:
        raise ValueError("duplicate stage name '%s'" % name)
      self.names.append(name)

  @staticmethod
  def for_service(githash):
    res = list(db.select("services", what="json", where="githash=$githash", vars=locals()))
    if not res:
      raise ValueError("service %s not found" % githash)
    return StageSpec(json.loads(res[0].json).get('stages'))

  # The stage a ticket starts in (None for a single-stage service)
  def first(self):
    return self.names[0] if self.names else None

  # The stage after the given one, or None if it is the last one
  def next(self, stage):
    if stage not in self.names:
      return None
    i = self.names.index(stage)
    return self.names[i+1] if i + 1 < len(self.names) else None

  # Position of the stage and number of stages, used to scale progress
  def position(self, stage):
    if stage in self.names:
      return (self.names.index(stage), len(self.names))
    return (0, 1)


# =====================
# RESTful API
# =====================

def my_json_converter(o):
    if isinstance(o, datetime.datetime):
        return o.__str__()
    if isinstance(o, datetime.timedelta):
        return o.__str__()

def query_as_array_of_dict(qresult, fields):
  darray = []
  for row in qresult:
    drow = {}
    for field in fields:
      drow[field] = row[field]
    darray.append(drow)
  return darray;

def query_as_json(qresult, fields):
  darray = query_as_array_of_dict(qresult, fields)
  return json.dumps({"result" : darray}, default=my_json_converter)

def query_as_csv(qresult, fields):
  strout = io.StringIO()
  csvout = csv.DictWriter(strout, fieldnames=fields, extrasaction='ignore')
  csvout.writerows(qresult)
  return strout.getvalue()

def query_as_reqfmt(qresult, fields):
  if 'format' in web.input() and web.input().format == 'json':
    web.header('Content-Type','application/json')
    return query_as_json(qresult, fields)
  else:
    web.header('Content-Type','text/csv')
    return query_as_csv(qresult, fields)

def directory_as_csv(dir_path):
  files = list(filter(os.path.isfile, glob.glob(dir_path + "/*")))
  files.sort(key=lambda x: os.path.getmtime(x))
  table = [(i,os.path.basename(files[i])) for i in range(len(files))]
  strout = io.StringIO()
  csvout = csv.writer(strout)
  csvout.writerows(table)
  return strout.getvalue()

def get_indexed_file(dir_path, index):
  files = list(filter(os.path.isfile, glob.glob(dir_path + "/*")))
  files.sort(key=lambda x: os.path.getmtime(x))
  if index >= 0 and index < len(files):
    return files[index]


class AbstractAPI(object):

  # Check if the user is authorized to be here
  def check_auth(self):
    if is_logged_in() is False:
      self.raise_unauthorized("You are not logged in!")

  # Raise an unauthorized error with a message
  def raise_unauthorized(self, message = "unauthorized"):
    raise web.HTTPError("401 unauthorized", {}, message)

  # Raise an unauthorized error with a message
  def raise_badrequest(self, message = "bad request"):
    raise web.HTTPError("400 bad request", {}, message)

  # Get the githash of the requested service, either by name or by githash
  def get_service_githash(self):

    # If githash specified, we are done
    if 'githash' in web.input():
      return web.input().githash

    # If name specified, find the latest service (highest dotted version, e.g. 1.2.3)
    if 'name' in web.input():
      name = web.input().name
      qresult = list(db.select("services", where="name=$name", vars=locals()))
      if len(qresult) == 0:
        self.raise_badrequest("Unable to find service named %s" % name)

      def version_key(row):
        def to_int(x):
          try:
            return int(x)
          except ValueError:
            return 0
        parts = ((row.version or '').split('.') + ['0','0','0'])[:3]
        return tuple(to_int(p) for p in parts)

      return max(qresult, key=version_key).githash

    # What do we do?
    self.raise_badrequest("Unable to find service: neither name nor githash specified")


class OAuthCallbackAPI:
  
  def GET(self):

    # Get the code from callback
    auth_code = web.input().code

    # Authorize via code
    user_info = OAuthHelper().authorize(auth_code)

    # Get the email
    email = user_info.get("email")
    alfabis_id=None

    # Create an account for the user with credential information
    res = db.select('users', where="email=$email", vars=locals())
    if res:
      stored_user_data = res[0]
      alfabis_id = stored_user_data.id
      is_admin = bool(stored_user_data.sysadmin)
    else:
      passwd=os.urandom(24).hex()
      print(user_info)
      alfabis_id = db.insert('users', email=email, passwd=passwd, dispname=user_info.get("name"))
      is_admin = False

    # Set the user information in the session
    sess.email = user_info.get('email')
    sess.name = user_info.get('name')
    sess.user_id = alfabis_id
    sess.is_admin = is_admin
    sess.loggedin = True

    # Redirect to the home page
    raise web.seeother(sess.return_uri)
    

class LoginAPI (AbstractAPI):

  def response(self):
    if 'format' in web.input() and web.input().format == 'json':
      return json.dumps({ 'result': {'email' : sess.email} })
    else:
      return ("logged in as %s \n" % sess.email);

  def GET(self):
    self.check_auth()
    return self.response()

  def POST(self):

    # Get the email and password of the user
    # try:
    token = web.input().token
    res = db.select('users', where='passwd=$token', vars=locals())

    if res:
      user_data = res[0];
      sess.loggedin = True
      sess.user_id = user_data.id
      sess.email = user_data.email
      sess.is_admin = bool(user_data.sysadmin)

      # Now that the user has used the token, generate a new token (so that there
      # is no security risk from sharing tokens)
      new_token=os.urandom(24).hex()
      db.update("users", where="passwd=$token", passwd = new_token, vars=locals())

      return self.response()

    else:
      sess.kill();
      raise web.unauthorized()

    #except:
    #  raise web.badrequest()

class ServicesAPI (AbstractAPI):

  def GET(self):
    
    self.check_auth()

    qresult = db.select("services", where='current=true');
    return query_as_reqfmt(qresult, ['name','githash','version','shortdesc'])


class ServicesDetailAPI (AbstractAPI):

  def GET(self, githash):
    
    self.check_auth()

    qresult = db.select("services", where="githash=$githash",vars=locals())
    if not qresult:
      self.raise_badrequest("Service %s is not available" % githash)
    json = qresult[0].json
    web.header('Content-Type','application/json')
    return json


class ServicesStatsAPI (AbstractAPI):

  def GET(self, githash):

    self.check_auth()

    # try:

    # The dictionary for the statistics
    retval = {}

    # Get the number of successful and failed tickets in the last 24 hours
    q1 = db.query(
      "select max(0,coalesce(sum(TH.status = 'success'),0)) as n_success, "
      "       max(0,coalesce(sum(TH.status in ( 'failed', 'timeout')),0)) as n_failed "
      "from ticket_history TH, tickets T where TH.ticket_id = T.id "
      "     and strftime('%s','now') - atime < 86400 "
      "     and service_githash = $githash", vars=locals())[0];

    retval['n_success'] = q1.n_success
    retval['n_failed'] = q1.n_failed

    # Get the average ticket duration
    if retval['n_success'] > 0:
      q2 = db.query(
        "select avg(runtime) as avg_duration "
        "from success_ticket_duration "
        "where service_githash = $githash "
        "      and strftime('%s','now') - endtime < 86400", vars=locals());

      retval['avg_duration'] = q2[0].avg_duration

    # Get the last time we heard from this service
    q3 = db.query(
      "select strftime('%s','now') - pingtime as deltat "
      "from services where githash=$githash", vars=locals());
    retval['last_heard_from'] = q3[0].deltat

    # Get the size of the queue for this service (all tickets in ready state)
    q4 = db.query(
      "select count(id) as count from tickets "
      "where service_githash=$githash "
      "      and status = 'ready'", vars=locals());
    retval['queue_length'] = q4[0].count

    # Return the results in requested format
    print(retval)
    return query_as_reqfmt([retval], list(retval.keys()))
      

    #except:
    #  self.raise_badrequest("Error getting statistics for service %s")



class TicketsAPIBase(AbstractAPI):

  # Make sure that the user has access to this particular
  # ticket. This also makes sure that the used is logged in
  def check_ticket_access(self, ticket_id, status_list = None):
    
    # Make sure we are actually logged in
    self.check_auth()

    # Check if the ticket belongs to this user
    if sess.is_admin is not True and TicketLogic(ticket_id).check_consumer_access(sess.user_id, status_list) is False:
      self.raise_badrequest("Ticket %s not found for user %s" % (ticket_id,sess.user_id))



  # Make sure we have access to a log entry
  def check_log_entry_access(self, log_id):

    # Make sure we are actually logged in
    self.check_auth()

    # Check if the ticket belongs to this user
    if TicketLogLogic(log_id).check_consumer_access(sess.user_id) is False:
      self.raise_badrequest("Log entry %s is not readable by user %s" % (log_id,sess.user_id))

  # Check ticket area for being allowed
  def check_file_area(self, area):
    if area not in ("input","result"):
      self.raise_badrequest("Invalid file area %s requested" % area)



class TicketsAPI (TicketsAPIBase):

  # List all the tickets (tickets)
  def GET(self):
    
    # The user must be logged in
    self.check_auth()

    # Select from the database
    user_id = sess.user_id
    qresult = db.query(
        ("select T.id, S.name as service, T.status from tickets T, services S "
         "where T.service_githash = S.githash and T.user_id = $user_id and T.status != 'deleted' "
         "order by T.id"),
        vars=locals());

    return query_as_reqfmt(qresult, ['id','service','status'])

  def POST(self):

    # The user must be logged in
    self.check_auth()

    # Get the requested service ID
    githash = self.get_service_githash()

    # Make sure the service exists
    res_svc = list(db.select("services",where="githash=$githash",vars=locals()))
    if len(res_svc) != 1:
      self.raise_badrequest("Service %s is not available" % githash)

    # Make sure that the user is allowed to create more tickets
    user_id = sess.user_id;
    n_tickets = db.query("select count(id) as count from tickets where user_id=$user_id and status <> 'deleted'",
                         vars=locals())[0].count;
    n_allowed = db.query("select max_tickets from users U, user_tiers T where U.id = $user_id and U.tier = T.tier",
                         vars=locals())[0].max_tickets;
    if(n_tickets >= n_allowed):
      self.raise_badrequest("Maximum allowed number of open tickets (%d) exceeded." % n_allowed)

    # Create a new ticket
    ticket_id = db.insert("tickets",user_id=sess.user_id,service_githash=githash,status="init")

    # Also add an entry into the history
    db.insert("ticket_history", ticket_id = ticket_id, status = "init")

    # Empty the directory for this ticket (in case it exists from a previous DB)
    for area in ('input','results','stages'):
      TicketLogic(ticket_id).erase_dir(area)

    return ticket_id


class TicketFilesAPI (TicketsAPIBase):

  def GET(self, ticket_id, area):

    # Make sure we have access to this ticket
    self.check_ticket_access(ticket_id)

    # Send the directory contents as CSV
    csv = TicketLogic(ticket_id).list_files(area)
    web.header('Content-Type','text/csv')
    return csv

  def POST(self, ticket_id, area):

    # Make sure we have access to this ticket
    self.check_ticket_access(ticket_id, ['init'])

    # Data directory
    x = web.input(myfile={})
    try:
      TicketLogic(ticket_id).receive_file(area, x.myfile)
      return "success"

    except:
      raise web.badrequest()


class TicketFileDownloadAPI (TicketsAPIBase):

  # Download the file
  def GET(self, ticket_id, area, file_index):

    # To download files, we must have claimed this ticket
    self.check_ticket_access(ticket_id)

    # Serve up the requested file
    filename = TicketLogic(ticket_id).get_nth_file(area, file_index)
    web.header("Content-Disposition", "attachment; filename=\"%s\"" % os.path.basename(filename))
    web.header("Content-Type", "application/octet-stream")
    web.header("Content-Length", os.path.getsize(filename))
    web.header("Content-transfer-encoding","binary")
    return open(filename, "rb").read()


class TicketStatusAPI (TicketsAPIBase):

  def GET(self, ticket_id):

    # Make sure we have access to this ticket
    self.check_ticket_access(ticket_id)

    # Return the status of this ticket 
    return db.select("tickets", where="id=$ticket_id", vars=locals())[0].status;

  def POST(self, ticket_id):

    # New status must be supplied
    new_status = web.input().status

    # Make sure we have the ticket 
    self.check_ticket_access(ticket_id, ["init"])

    # Check if the current status is appropriate for the new status
    if new_status == "ready":

      # Complete the job parameters: fill in defaults, require the required ones
      tl = TicketLogic(ticket_id)
      try:
        params = tl.get_param_spec().validate(tl.get_params())
      except ValueError as e:
        self.raise_badrequest("Invalid job parameters: %s" % e)

      with db.transaction():
        tl.set_params(params)
        rtn_status = tl.queue_first_stage()
        tl.append_log("info", "Ticket received and queued for processing")
        return rtn_status

    self.raise_badrequest("Changing ticket status to %s is not supported" % new_status)


class TicketLogAPI (TicketsAPIBase):

  def GET(self, ticket_id):

    # Make sure we have access to this ticket
    self.check_ticket_access(ticket_id)

    # Did the user specify a starting date
    start_id=0
    if "since" in web.input():
      start_id=web.input().since

    # Get all the log entries since the last one
    qresult = TicketLogic(ticket_id).get_logs(start_id)

    # Return the log entries
    return query_as_reqfmt(qresult, ['id','atime','category','attachments','message'])


class TicketLogAttachmentAPI (TicketsAPIBase):

  def GET(self, log_id):

    # Make sure we have access to this log entry
    self.check_log_entry_access(log_id)

    # Get the list of all attachments with URLs
    qresult = TicketLogLogic(log_id).get_attachments()

    # Return as CSV
    return query_as_reqfmt(qresult, ['id','description','mime_type','url'])


class TicketProgressAPI (TicketsAPIBase):

  def GET(self, ticket_id):

    # Make sure we have access to this ticket
    self.check_ticket_access(ticket_id)

    # Return progres as a string
    return TicketLogic(ticket_id).total_progress()
      

class TicketQueuePositionAPI (TicketsAPIBase):

  def GET(self, ticket_id):

    # Make sure we have access to this ticket
    self.check_ticket_access(ticket_id)

    # Return progres as a string
    return TicketLogic(ticket_id).queue_position()
    

# Return complete detail of a ticket in JSON
class TicketDetailAPI (TicketsAPIBase):

  def GET(self, ticket_id):

    # Make sure we have access to this ticket
    self.check_ticket_access(ticket_id)

    # Initialize the query result
    qr = TicketLogic(ticket_id).get_detail()

    # Return the JSON for this data
    web.header('Content-Type','application/json')
    return json.dumps({"result" : qr}, default=my_json_converter)

# Delete a ticket
class TicketDeleteAPI(TicketsAPIBase):

  def GET(self, ticket_id):

    self.check_ticket_access(ticket_id)
    return TicketLogic(ticket_id).delete_ticket()

class TicketRetryAPI(TicketsAPIBase):

  def GET(self, ticket_id):

    # Check that the status of the ticket is correct
    self.check_ticket_access(ticket_id, ["failed","timeout"])

    # TODO: check that the number of retries has not been exceeded
    return TicketLogic(ticket_id).retry()


# Base API for ticket provider classes    
# Get and set the job parameters of a ticket. Parameters can be set while the ticket
# is in 'init' state, in any number of calls. Each call merges the values sent into the
# values already stored, and a JSON null removes a value. Values are sent as a JSON
# object (Content-Type: application/json) or as form fields.
class TicketParamsAPI(TicketsAPIBase):

  def GET(self, ticket_id):

    # Make sure we have access to this ticket
    self.check_ticket_access(ticket_id)

    web.header('Content-Type','application/json')
    return json.dumps(TicketLogic(ticket_id).get_params())

  def POST(self, ticket_id):

    # Make sure we have the ticket and that it has not been submitted
    # (check_ticket_access skips the status check for admins, so check it here too)
    self.check_ticket_access(ticket_id, ["init"])
    if db.select("tickets", where="id=$ticket_id", vars=locals())[0].status != "init":
      self.raise_badrequest("Parameters can only be set before the ticket is submitted")
    tl = TicketLogic(ticket_id)

    # Read the values
    if web.ctx.env.get('CONTENT_TYPE', '').startswith('application/json'):
      try:
        values = json.loads(web.data())
      except ValueError:
        self.raise_badrequest("Request body is not valid JSON")
      if not isinstance(values, dict):
        self.raise_badrequest("Request body must be a JSON object")
    else:
      values = dict(web.input())

    # Check the values that were sent and merge them into the stored values
    try:
      spec = tl.get_param_spec()
      for k in values:
        if k not in spec.params:
          raise ValueError("unknown parameter '%s'" % k)
      checked = spec.validate({k: v for k, v in values.items() if v is not None}, partial=True)
    except ValueError as e:
      self.raise_badrequest("Invalid job parameters: %s" % e)

    with db.transaction():
      params = tl.get_params()
      params.update(checked)
      for k, v in values.items():
        if v is None:
          params.pop(k, None)
      tl.set_params(params)

    web.header('Content-Type','application/json')
    return json.dumps(params)


class ProviderAPIBase(AbstractAPI):

  # Make sure that the user has access to the named service
  def check_service_access_by_githash(self, service_githash):

    # Make sure we are actually logged in
    self.check_auth()

    # Check if the user has access to this service's tickets
    if ServiceLogic(service_githash).check_provider_access(sess.user_id) is False:
      self.raise_unauthorized("You are not a provider for service %s " % service_githash)
    
  # Check if the provider has access to a given ticket
  def check_ticket_access(self, ticket_id, status_list = None):

    # Make sure we are actually logged in
    self.check_auth()

    # Check if the ticket belongs to this user
    if TicketLogic(ticket_id).check_provider_access(sess.user_id, status_list) is False:
      self.raise_badrequest("Ticket %s not found for user %s" % (ticket_id,sess.user_id))

  # Check if the provider has claimed the ticket
  def check_ticket_claimed(self, ticket_id):

    # Make sure we are actually logged in
    self.check_auth()

    # Check if the ticket belongs to this user
    if TicketLogic(ticket_id).check_provider_claimed(sess.user_id) is False:
      self.raise_badrequest("Ticket %s has not been claimed by user %s" % (ticket_id,sess.user_id))

    # Check that the ticket has not been deleted
    if TicketLogic(ticket_id).is_not_deleted() is False:
      self.raise_badrequest("Ticket %s has been deleted " % ticket_id)

  # Check if the provider can edit a log entry
  def check_log_entry_access(self, log_id):

    # Make sure we are actually logged in
    self.check_auth()

    # Check if the ticket belongs to this user
    if TicketLogLogic(log_id).check_provider_access(sess.user_id, ('open')) is False:
      self.raise_badrequest("Log entry %s is not writable by user %s" % (log_id,sess.user_id))

  # Get the provider name and code from web input
  def get_provider_info(self):

    # Get the provider name
    provider_name = web.input().provider

    # Get the optional provider code
    provider_code = "default"
    if 'code' in web.input():
      provider_code = web.input().code

    return (provider_name, provider_code)

  # Get the optional 'timeout' parameter (seconds) for a temporary claim. Returns
  # None (permanent claim) if the parameter is absent or empty.
  def get_claim_timeout(self):
    timeout = web.input().get('timeout')
    if timeout is None or timeout == '':
      return None
    try:
      timeout = int(timeout)
    except ValueError:
      self.raise_badrequest("Parameter 'timeout' must be a positive integer")
    if timeout <= 0:
      self.raise_badrequest("Parameter 'timeout' must be a positive integer")
    return timeout

  # Check that the given stage exists in the service (None is always allowed)
  def check_stage(self, githash, stage):
    if stage is not None and stage not in StageSpec.for_service(githash).names:
      self.raise_badrequest("Service %s has no stage %s" % (githash, stage))

  # Parse the 'services' parameter: a comma-separated list where each entry is a
  # service githash, matching every stage of the service, or githash:stage, matching
  # only that stage. Checks that the caller provides each service and that each
  # stage exists. Returns a list of (githash, stage) pairs, stage None for any stage.
  def get_service_stage_list(self):
    if "services" not in web.input():
      self.raise_badrequest("Missing 'services' parameter")

    result = []
    for entry in web.input().services.split(','):
      (githash, sep, stage) = entry.partition(':')
      stage = stage if sep else None
      self.check_service_access_by_githash(githash)
      self.check_stage(githash, stage)
      result.append((githash, stage))
    return result

  # Output fields of the claim and available endpoints, plus 'stage'. In CSV the stage
  # column is only added if the caller asks for it with with_stage=1, because existing
  # clients (e.g. the itksnap-dss Python package) break on an extra CSV column.
  def fields_with_stage(self, fields):
    inp = web.input()
    if inp.get('format') == 'json' or inp.get('with_stage') in ('1', 'true'):
      return fields + ['stage']
    return fields





class ProviderServicesAPI (ProviderAPIBase):

  # List all the tickets (tickets)
  def GET(self):
    
    # The user must be logged in
    self.check_auth()

    # Just list all the services that the provider has access to
    user_id = sess.user_id
    qresult = db.query(
        "select S.name,S.version,S.githash,PA.provider "
        "from services S, provider_access PA, provider_services PS "
        "where S.githash = PS.service_githash and PA.provider = PS.provider_name "
        "  and PA.user_id = $user_id and S.current = TRUE",
        vars=locals());

    return query_as_reqfmt(qresult, ['name','version','githash','provider'])


class ProviderServiceClaimsAPI (ProviderAPIBase):

  # List all the claimed tickets for this service
  def GET(self, service_githash):

    # The user must have access to the service name
    self.check_service_access_by_githash(service_name)

    # List all of the tickets that are under this service and claimed by this provider
    user_id = sess.user_id
    qresult = db.query(
        "select C.*, S.name as service_name from claim_history C, tickets T, services S "
        "where T.service_id = S.id and C.ticket_id = T.id"
        "  and S.name = $service_name"
        "  and T.status = 'claimed'"
        "  and C.provider_id = $user_id",
        vars=locals());

    return query_as_reqfmt(qresult, ['ticket_id','service_name','provider_code','atime'])

  # Claim the highest priority ticket under this service
  def POST(self, service_githash):

    # The user must have access to the service name
    self.check_service_access_by_githash(service_githash)

    # Get the provider info
    (provider_name, provider_code) = self.get_provider_info()

    # Optional: claim only temporarily, for this many seconds
    timeout = self.get_claim_timeout()

    # Optional: claim only a ticket in this stage
    stage = web.input().get('stage') or None
    self.check_stage(service_githash, stage)

    # Try to claim the ticket
    ticket_id = ServiceLogic(service_githash).claim_ticket(
      sess.user_id, provider_name, provider_code, timeout, stage)

    # If there is no ticket to claim, we return 0, this is more meaningful than
    # a bad request header
    if ticket_id is None:
      return -1;

    # Return the claimed ticket ID
    return ticket_id

class ProviderMultipleServiceClaimsAPI (ProviderAPIBase):

  # The caller passes in a comma-separated list of services, each optionally limited
  # to one stage (githash:stage; see get_service_stage_list). The server returns the
  # ticket ID, service git-hash, status and stage of the claimed ticket.
  def POST(self):

    svclist = self.get_service_stage_list()

    # Get the provider info
    (provider_name, provider_code) = self.get_provider_info()

    # Optional: claim only temporarily, for this many seconds
    timeout = self.get_claim_timeout()

    # Call the business logic method
    qresult = ClaimLogic(sess.user_id, provider_name, provider_code).claim_multiservice(svclist, timeout)
    if qresult is not None:
      return query_as_reqfmt(qresult, self.fields_with_stage(['id', 'service_githash', 'status']))


class ProviderTicketClaimAPI (ProviderAPIBase):

  # Claim this specific ticket, typically when a job queued under a temporary claim
  # starts working on it. Without a 'timeout' parameter the claim is permanent;
  # with 'timeout' it expires that many seconds from now. Succeeds if the caller
  # (same provider and code) holds a live temporary claim on the ticket, or if the
  # ticket is 'ready'. Fails if the ticket is permanently claimed (even by the
  # caller), temporarily claimed by another provider instance, or finished.
  # See ClaimLogic.renew_claim.
  def POST(self, ticket_id):

    self.check_ticket_access(ticket_id)
    (provider_name, provider_code) = self.get_provider_info()
    timeout = self.get_claim_timeout()

    if not ClaimLogic(sess.user_id, provider_name, provider_code).renew_claim(int(ticket_id), timeout):
      self.raise_badrequest("Ticket %s is not available to provider %s instance %s"
                            % (ticket_id, provider_name, provider_code))

    return ticket_id


class ProviderMultipleServiceAvailableAPI (ProviderAPIBase):

  # The caller passes in a comma-separated list of services. The server returns the
  # services that currently have 'ready' tickets, in the order in which claims would
  # be served (same priority as ClaimLogic.claim_multiservice), without claiming
  # anything. This lets a provider allocate resources (e.g., a GPU) before claiming,
  # while leaving the tickets in the queue. There is no reservation: by the time the
  # provider claims, another provider may have taken the ticket.
  # Each service may be limited to one stage (githash:stage), and the output has one
  # line per service and stage.
  def POST(self):

    svclist = self.get_service_stage_list()
    githash_list = [g for (g, stage) in svclist]

    # Polling for work counts as the provider being alive, same as claiming
    db.update("services", where="githash in $githash_list",
              pingtime=web.SQLLiteral("strftime('%s','now')"), vars=locals())

    # Tickets whose temporary claims lapsed count as available again
    ClaimLogic.release_expired_claims()

    qresult = db.query(
      web.SQLQuery(
        "select T.service_githash, S.name as service_name, count(*) as ready_tickets, T.stage "
        "from tickets T join services S on S.githash = T.service_githash "
        "where T.status = 'ready' and ") + service_stage_filter(svclist) +
      web.SQLQuery(
        "group by T.service_githash, S.name, T.stage "
        "order by min(T.id) asc"))

    return query_as_reqfmt(qresult, self.fields_with_stage(['service_githash', 'service_name', 'ready_tickets']))


class ProviderTicketStatusAPI (ProviderAPIBase):

  # Provide the status of this ticket
  def GET(self, ticket_id):
    
    # The user must be logged in and have access to this ticket
    self.check_ticket_access(ticket_id)

    # Return the status of this ticket 
    return db.select("tickets", where="id=$ticket_id", vars=locals())[0].status;

  # Set the status of the ticket
  def POST(self, ticket_id):

    # Make sure we have access to this ticket
    self.check_ticket_claimed(ticket_id)

    # Get the new desired status
    new_status = web.input().status

    # 'ready' means that the current stage is done: the ticket moves to the next stage
    if new_status == "ready":
      try:
        return TicketLogic(ticket_id).advance_stage()
      except ValueError as e:
        self.raise_badrequest(str(e))

    # Check if the current status is appropriate for the new status
    if new_status not in ["failed", "success"]:
      self.raise_badrequest("Cannot set status of ticket to %s" % new_status)

    # Set the status of the ticket in the database
    return TicketLogic(ticket_id).set_status(new_status)



# Get the job parameters of a claimed ticket, as a JSON object. Defaults have been
# filled in when the ticket was submitted.
class ProviderTicketParamsAPI (ProviderAPIBase):

  def GET(self, ticket_id):

    # We must have claimed this ticket
    self.check_ticket_claimed(ticket_id)

    web.header('Content-Type','application/json')
    return json.dumps(TicketLogic(ticket_id).get_params())


class ProviderTicketFilesAPI (ProviderAPIBase):

  # List all of the files associated with this ticket
  def GET(self, ticket_id, area):
    
    # In order to list files, we must have claimed this ticket
    self.check_ticket_claimed(ticket_id)

    # Return listing as CSV
    csv = TicketLogic(ticket_id).list_files(area)
    web.header('Content-Type','text/csv')
    return csv

  def POST(self, ticket_id, area):

    # Make sure we have access to this ticket
    self.check_ticket_claimed(ticket_id)

    # Get the form parameters and store file
    x = web.input(myfile={})
    try:
      TicketLogic(ticket_id).receive_file(area, x.myfile)
      return "success"

    except:
      raise web.badrequest()


# Read-only access to the results of an earlier stage of a multi-stage ticket
class ProviderTicketStageFilesAPI (ProviderAPIBase):

  # Check that the ticket is claimed and that the stage comes before the current one
  def check_stage_area(self, ticket_id, stage):
    self.check_ticket_claimed(ticket_id)
    tl = TicketLogic(ticket_id)
    names = tl.get_stage_spec().names
    current = tl.get_stage()
    if stage not in names or current not in names or names.index(stage) >= names.index(current):
      self.raise_badrequest("Stage %s of ticket %s has no results" % (stage, ticket_id))
    return tl

  # List the files of the stage
  def GET(self, ticket_id, stage, file_index=None):
    tl = self.check_stage_area(ticket_id, stage)
    if file_index is None:
      web.header('Content-Type','text/csv')
      return tl.list_files("stages/%s" % stage)

    filename = get_indexed_file(tl.get_filedir("stages/%s" % stage), int(file_index))
    if filename is None:
      self.raise_badrequest("File %s does not exist for ticket %s" % (file_index, ticket_id))
    web.header("Content-Disposition", "attachment; filename=\"%s\"" % os.path.basename(filename))
    web.header("Content-Type", "application/octet-stream")
    web.header("Content-transfer-encoding","binary")
    return open(filename, "rb").read()


class ProviderTicketFileDownloadAPI (ProviderAPIBase):

  # Download the file
  def GET(self, ticket_id, area, file_index):

    # To download files, we must have claimed this ticket
    self.check_ticket_claimed(ticket_id)

    # Serve up the requested file
    filename = TicketLogic(ticket_id).get_nth_file(area, file_index)
    web.header("Content-Disposition", "attachment; filename=\"%s\"" % os.path.basename(filename))
    web.header("Content-Type", "application/octet-stream")
    web.header("Content-transfer-encoding","binary")
    return open(filename, "rb").read()


# Creates a log message. All the 'free' attachments associated with the ticket 
# will be associated with the current log message
class ProviderTicketLogAPI (ProviderAPIBase):

  # Add an error or warning message
  def POST(self, ticket_id, category):

    # To post to the log, we must have claimed this ticket
    self.check_ticket_claimed(ticket_id)

    # Add log entry and get log id
    return TicketLogic(ticket_id).append_log(category, web.input().message)


# This class handles associating attachments with ticket.
class ProviderTicketAttachmentAPI (ProviderAPIBase):

  # Upload an attachment for a ticket
  def POST(self, ticket_id):

    # To post to the log, we must have claimed this ticket
    self.check_ticket_claimed(ticket_id)

    # Read the input ONCE: web.py's multipart parser reads the (non-seekable)
    # request body stream on each web.input() call, so calling it more than
    # once per request silently empties the uploaded file on later calls.
    x = web.input(myfile={})

    # Get the description
    if "desc" not in x:
      self.raise_badrequest("Missing attachment description for log entry %d", log_id)

    # Mime type is optional
    mime_type = None
    if "mime_type" in x:
      mime_type = x.mime_type

    # Create an entry for the attachment in the database
    filepath=x.myfile.filename.replace('\\','/')
    filename=filepath.split('/')[-1]
    tlogic = TicketLogic(ticket_id)
    (aid, ahash, afile) = tlogic.add_attachment(x.desc, filename, mime_type)

    # Store the attachment
    with open(afile,'wb') as fout: # creates the file where the uploaded file should be stored
      shutil.copyfileobj(x.myfile.file, fout) # streams the uploaded file to the newly created file.

    # Return the aid
    return aid


class ProviderTicketProgressAPI (ProviderAPIBase):

  # Get the progress for a particular chunk
  def GET(self, ticket_id):

    # To post progress, we must have claimed this ticket
    self.check_ticket_claimed(ticket_id)

    # Return the progress value
    return TicketLogic(ticket_id).total_progress()


  # Set the progress for a particular chunk
  def POST(self, ticket_id):

    # To post progress, we must have claimed this ticket
    self.check_ticket_claimed(ticket_id)

    # Write the progress 
    TicketLogic(ticket_id).set_chunk_progress(
      web.input().chunk_start, web.input().chunk_end, web.input().progress)

    return "success";


# Serves the bundled static/ assets (CSS, JS, images) under /static/... .
# web.py's built-in dev server (app.run()) has its own automatic /static/
# file serving (StaticMiddleware, in web/httpserver.py), but it only serves
# a `static/` directory relative to the process's CWD, and it's never
# applied at all when running under a real WSGI server (the
# `application = app.wsgifunc()` path uWSGI etc. use) -- since static/ is
# bundled inside the installed package now, not the CWD, this route
# replaces that behavior explicitly so it works the same way in both
# deployment modes. No authentication, matching the previous CWD-based
# static serving (and consistent with these being public CSS/JS/image
# assets referenced directly from HTML).
class StaticFileAPI:

  def GET(self, relpath):
    static_root = pathlib.Path(str(importlib.resources.files('itksnap_dss_server') / 'static')).resolve()
    target = (static_root / relpath).resolve()

    # Guard against path traversal (e.g. /static/../../../etc/passwd)
    if not target.is_relative_to(static_root) or not target.is_file():
      raise web.notfound()

    web.header('Content-Type', guess_mimetype(str(target)))
    return open(target, 'rb').read()


# This API is for downloading blobs directly by a UUID code - clickable and shareable
# links. There is no authentication involved
class DirectDownloadAPI (AbstractAPI):

  # There is only a GET method
  def GET(self, hashstr):

    # Find the blob in log attachments
    pattern = hashstr + '%'
    res = db.select("ticket_attachment", where="uuid like $pattern", vars=locals());

    # Did we find a blob?
    if not res:
      self.raise_badrequest("Resource %s not found" % hashstr)

    # Get the dict for the first row
    row = res[0]

    # The directory of the file
    filedir = '%s/attachments/%08d' % (datastore_root, int(row.ticket_id))

    # Find the file in the directory
    for file in os.listdir(filedir):
      if file.startswith(row.uuid):
        web.header("Content-Type", row.mime_type)
        return open(filedir + '/' + file,"rb").read() # Notice 'rb' for reading images

    self.raise_badrequest("Resource %s not found in directory" % hashstr)

     
class AdminAbstractAPI(AbstractAPI):

  # Check authorization at administrator level
  def check_auth(self):
    super(AdminAbstractAPI,self).check_auth()
    email = sess.email
    res = db.select('users', where="email=$email", vars=locals())
    if not res[0].sysadmin:
      self.raise_unauthorized("Insufficient privileges")


class AdminProvidersAPI(AdminAbstractAPI):

  def GET(self):
    self.check_auth()

    # Generate list of available providers
    res = db.select('providers');
    return query_as_reqfmt(res, ['name'])

  def POST(self):
    self.check_auth()

    # Create a new provider
    pname = web.input().name

    # If the provider does not exist, add them, otherwise mark them as current
    db.query(
      "insert into providers values($pname, true) "
      "    on conflict (name) do update set current=true;", vars=locals());

    # Return if successful
    return "success"
    

class AdminProviderDeleteAPI(AdminAbstractAPI):

  def GET(self, provider):
    self.check_auth()

    # Make the provider inactive
    db.update("providers", where="name=$provider", current=False, vars=locals())

    # Detach provider from all its services
    db.update("provider_services", where="provider_name=$provider", current=False, vars=locals())
    
    # Clear the orphaned services
    ProviderServiceLogic().clean_orphaned_services()


class AdminProviderUsersAPI(AdminAbstractAPI):

  def GET(self,provider):
    self.check_auth()
    res = db.query(
        "select U.id, U.email,P.admin from users U, provider_access P "
        "where U.id = P.user_id and P.provider = $provider", vars=locals())
    return query_as_reqfmt(res, ['id', 'email','admin'])

  def POST(self,provider):
    self.check_auth()
    email = web.input().email
    isadmin = None
    if 'admin' in web.input():
      isadmin=int(web.input().admin)

    res = list(db.select('users', where="email=$email", vars=locals()))
    if len(res) != 1:
      self.raise_unauthorized('Email unrecognized by the system')
    user_id = res[0].id

    with db.transaction():
      db.delete('provider_access', where='user_id=$user_id and provider=$provider', vars=locals())
      db.insert('provider_access', user_id=user_id, provider=provider, admin=bool(isadmin))

    return 'Added user %s to provider %s' % (email, provider)

class AdminProviderUsersDeleteAPI(AdminAbstractAPI):

  def GET(self,provider,user_id):
    self.check_auth()
    with db.transaction():
      db.delete('provider_access', where='user_id=$user_id and provider=$provider', vars=locals())


class AdminProviderServicesAPI(AdminAbstractAPI):

  # List all provider services
  def GET(self, provider):
    self.check_auth()
    res = db.query(
      "select * from services S, provider_services P "
      "where S.githash = P.service_githash and P.provider_name = $provider and S.current = TRUE "
      "order by S.name, S.version", vars=locals())
    return query_as_reqfmt(res, ['name','version','githash','shortdesc'])

  # Add a service for a provider
  def POST(self, provider):
    self.check_auth()

    # The repo must be supplied
    repo_url = web.input().repo

    # The reference can be a githash or a branch or a tag
    ref_spec = web.input().ref

    # Create temporary directory to check out repo
    d_temp = tempfile.mkdtemp()
    os.environ['GIT_TERMINAL_PROMPT'] = '0'

    try:
      # Fetch the remote repository
      repo = Repo.clone_from(repo_url, d_temp)
      repo.remotes.origin.fetch(ref_spec)
      repo.git.checkout('FETCH_HEAD')

      # Get the GitHash of the checkin
      githash = repo.head.object.hexsha

    except:
      print(traceback.format_exc())
      self.raise_badrequest("Error fetching Git repository")

    try:
      # Read the json service descriptor
      f_json = open(os.path.join(repo.working_dir,'service.json'))
      j = json.load(f_json)
      f_json.close()

    except:
      print(traceback.format_exc())
      self.raise_badrequest("Error parsing service.json file")

    # Check the declaration of job parameters, if any
    try:
      ParameterSpec(j.get('parameters'))
    except ValueError as e:
      self.raise_badrequest("Invalid parameters in service.json: %s" % e)

    # Check the declaration of stages, if any
    try:
      StageSpec(j.get('stages'))
    except ValueError as e:
      self.raise_badrequest("Invalid stages in service.json: %s" % e)

    # Check if the service clashes with an existing service. In that case
    # we reject this update
    q_clash=db.query(
      "select count(githash) as count from services "
      "where name=$j['name'] and version=$j['version'] and current=TRUE "
      "      and githash <> $githash ", vars=locals())

    if q_clash[0].count > 0:
      self.raise_badrequest("A service with same name and version already exists")

    # Perform checkin of the new repo
    with db.transaction():

      # Insert the actual service. If the service exists, mark it as current. We assume
      # that the attributes of a service stay fixed if the githash has not changed, which
      # is the basic assumption with using git!
      jdump = json.dumps(j)
      shortdesc = j['shortdesc'][:78]
      db.query(
        "insert into services (name,githash,version,shortdesc,json) "
        "    values ($j['name'], $githash, $j['version'], $shortdesc, $jdump) "
        "    on conflict (githash) do update set current = true ", vars = locals());

      # Assign the service to the provider
      db.query(
        "insert into provider_services (provider_name, service_githash) values($provider, $githash) "
        "    on conflict (provider_name, service_githash) "
        "    do update set current = true", vars=locals())

    # Create a copy of the repo in the datastore directory
    saved_dir = '%s/services/%s' % (datastore_root, githash)
    if not os.path.exists(saved_dir):
      os.makedirs(saved_dir)
      repo.clone(os.path.abspath(saved_dir))

    # Finally, return the githash
    return githash
    
    
class AdminProviderServicesDeleteAPI(AdminAbstractAPI):

  def GET(self, provider, githash):
    self.check_auth()

    # Clear the current flag in the provider_service relation (provider no longer offers service)
    db.update("provider_services", 
              where="service_githash=$githash and provider_name=$provider",
              current=False, vars=locals())

    # If there are any orphaned services as the result of this, remove them
    ProviderServiceLogic().clean_orphaned_services()

    # Success
    return "success"


class AdminTicketsAPI(AdminAbstractAPI):

  # Get all the tickets with status
  def GET(self):

    self.check_auth();

    # Select from the database
    qresult = db.query(
      "select T.id, T.status, T.stage, U.email, "
      "       case when S.name is null then T.service_githash else S.name end as service, "
      "       round((max(TH.atime) - min(TH.atime)) / 60.0) as duration  "
      "from tickets T "
      "       left join services S on T.service_githash = S.githash "
      "       left join users U on T.user_id = U.id "
      "       left join ticket_history TH on T.id = TH.ticket_id "
      "where T.status != 'deleted' "
      "group by T.id, T.status, T.stage, U.email, service "
      "order by T.id");

    return query_as_reqfmt(qresult, ['id','email','service','status','duration','stage'])


class AdminPurgeTicketsAPI(AdminAbstractAPI):

  def POST(self, ticket_mode):

    self.check_auth();

    # Check the number of days to purge
    if 'days' in web.input():
      purge_seconds = float(web.input().days) * 86400
    elif 'hours' in web.input():
      purge_seconds = float(web.input().hours) * 3600
    else:
      purge_seconds = 7 * 86400

    # What kinds of tickets to purge (completed or all)
    if ticket_mode == 'completed':
      status_list="('failed','success','timeout')"
    else:
      status_list="('failed','success','timeout','init','ready','claimed')"

    # List the tickets that can be purged
    qresult = list(db.query(
      "select T.id,H.atime,T.status from tickets T, ticket_history H "
      "where T.id = H.ticket_id and T.status in %s "
      "  and H.status = 'init' and strftime('%%s','now') - H.atime > $purge_seconds" % status_list,
      vars=locals()));

    # Purge each of the tickets in the list
    for row in qresult:
      TicketLogic(row.id).delete_ticket()

    # Get the list of tickets
    return "Purged %d tickets" % len(qresult)



# itksnap_dss_server.cli:main calls this to actually run the stand-alone dev server
# (pargs was parsed at the top of this file, alongside the rest of the
# command-line configuration, since it must exist before any of the
# module-level setup above -- db connect, session init, route table -- runs).
def main_server():
  if pargs.server:
    # web.py's app.run() unconditionally wraps the WSGI app with its own
    # StaticMiddleware, which intercepts every /static/... request BEFORE
    # our own StaticFileAPI route ever sees it, and serves it from a
    # `static/` directory relative to the process's CWD -- which no longer
    # exists there now that static/ is bundled inside the installed package.
    # Disable that middleware (a no-op passthrough) so our route, which
    # correctly serves the bundled static/ directory, actually runs.
    import web.httpserver

    class _NoOpStaticMiddleware:
      def __init__(self, wrapped_app, prefix="/static/"):
        self.wrapped_app = wrapped_app
      def __call__(self, environ, start_response):
        return self.wrapped_app(environ, start_response)

    web.httpserver.StaticMiddleware = _NoOpStaticMiddleware

    # web.py's app.run() reads the port from sys.argv[1:], with sys.argv[0]
    # treated as the program name -- so the port string must be at index 1,
    # not 0.
    sys.argv = [sys.argv[0], str(pargs.port)]
    app.run()
  # else: nothing to do here -- a WSGI server imports `application` (below)
  # directly and never calls main_server() at all.

# Exposed at import time (not inside main_server()) so a WSGI server can do
# `module = itksnap_dss_server.app:application` with zero function calls,
# exactly as before this file moved into a package.
if not pargs.server:
  application = app.wsgifunc()
