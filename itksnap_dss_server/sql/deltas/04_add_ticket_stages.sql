/* Multi-stage services: the current stage of a ticket, and the stage in which each
   claim was made. Null for single-stage services (all existing tickets and claims). */
alter table tickets add column stage text default null;
alter table claim_history add column stage text default null;
